"""Per-namespace, self-initializing Postgres schemas for Era's host-side journals.

The session journal, the query-practice bridge journal and the Codex hook
queue each used to be a dedicated SQLite file per namespace/root, created
lazily on first open. There is no fixed, enumerable set of these at deploy
time (a namespace is only known at runtime), so they cannot go through
Alembic the way the single `core` schema does. Instead each gets its own
Postgres schema, named deterministically from its old file path/namespace
key, created idempotently on first open with plain ``CREATE TABLE IF NOT
EXISTS`` DDL — the same self-initializing shape these journals already had.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from . import pg
from .pg import PgConnection


def schema_name(kind: str, key: str) -> str:
    """Deterministic Postgres schema name for one namespace/root's journal."""
    if kind not in ("host_session", "host_query_practice", "host_hooks"):
        raise ValueError("invalid_namespace_schema_kind")
    return kind + "_" + hashlib.sha256(key.encode()).hexdigest()[:24]


def schema_exists(kind: str, key: str, *, settings: Mapping[str, Any] | None = None) -> bool:
    """Check whether a namespace's schema has ever been created, without creating it.

    Replaces a file-existence check (``Path.exists()``) that made sense when
    this journal was a lazily-created SQLite file; there is no file to check
    anymore, so callers that used to skip work for "no journal yet" need this
    instead.
    """
    resolved = pg.settings_from_env() if settings is None else dict(settings)
    schema = schema_name(kind, key)
    raw = pg.checkout(resolved)
    try:
        return raw.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name=%s", (schema,)).fetchone() is not None
    finally:
        pg.release(raw, resolved)


def open_namespace_schema(kind: str, key: str, ddl_statements: list[str], *, settings: Mapping[str, Any] | None = None) -> PgConnection:
    """Open a per-namespace schema, creating it and its tables if this is the first use."""
    resolved = pg.settings_from_env() if settings is None else dict(settings)
    schema = schema_name(kind, key)
    raw = pg.checkout(resolved)
    try:
        pg.advisory_lock(raw, f"era-namespace-init:{schema}")
        try:
            with raw.transaction():
                exists = raw.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (schema,)).fetchone()
                if exists and kind == "host_session" and ddl_statements:
                    import re

                    required = {match[1] for statement in ddl_statements if (match := re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", statement))}
                    present = {row[0] for row in raw.execute("SELECT relname FROM pg_class WHERE relnamespace=to_regnamespace(%s) AND relkind='r'", (schema,))}
                    if not required <= present:
                        raise RuntimeError("session_journal_tables_missing:" + ",".join(sorted(required - present)))
                if exists or ddl_statements:
                    raw.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                raw.execute(f'SET search_path TO "{schema}"')
                for statement in ddl_statements:
                    raw.execute(statement)
        finally:
            raw.execute("SELECT pg_advisory_unlock(%s)", (_advisory_key(f"era-namespace-init:{schema}"),))
    except BaseException:
        pg.release(raw, resolved)
        raise
    return PgConnection(raw, schema=schema, settings=resolved)


def _advisory_key(key: str) -> int:
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF
