"""Postgres schema and access for an Era memory owner.

Each Era "root" (the default install, a named ``ERA_PROFILE``, or a
standalone ``data_dir``) gets its own Postgres schema inside one shared
database/server, the same isolation the old per-root ``era-<profile>.db``
SQLite file gave. ``config.DB_PATH`` stays the stable per-root identifier
used to derive that schema name and to preserve existing learning-root
containment checks elsewhere (``era.hosts.owner_stage`` and friends), even
though no file is ever created at that path anymore.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg

from ..foundation import config
from ..foundation.redaction import safe
from . import fts as fts_index, integrity
from . import pg
from .pg import PgConnection
from .pg_schema import schema_name as _schema_name
from .records import Records
from .artifacts import ArtifactWrites
from .core_memory import MemoryRows
from .owner_profile import OwnerProfile
from .task_reports import TaskReports
from .usage_records import UsageRecords
from .standalone_session_records import SessionRecords
from .network_owner_records import NetworkAdmissionRecords
from .query_practice_records import PracticeDeliveryRecords
from .beacon_relations_records import RelationRecords
from .provenance_records import LineageRecords
from .polygon_records import ExerciseRecords
from .mindset_records import MindsetRecords
from .envs_records import HarnessRecords
from .long_experience_records import LongExperienceRecords
from .fa_records import FaRecords
from .judge_records import JudgeRecords
from .heartbeat_records import HeartbeatRecords
from .verifier_records import VerifierRecords
from .condense_records import CondenseRecords
from .mutation_op_records import MutationOpRecords
from .operation_records import OperationRecords
from .borrow_records import BorrowRecords
from .lifecycle_records import LifecycleRecords
from .practice_records import PracticeRecords
from .trajectory_records import TrajectoryRecords
from .weight_records import WeightRecords

# Serialize nested read-modify-write operations within this process only.
WRITE_LOCK = threading.RLock()

SCHEMA_VERSION = 1
FTS_SCHEMA_VERSION = fts_index.FTS_SCHEMA_VERSION

_local = threading.local()
_migrations_lock = threading.Lock()


def _after_fork() -> None:
    # Pooled connections and locks inherited from a parent must never be
    # reused by the child. Its first connect must acquire its own resources.
    global _local, WRITE_LOCK, _migrations_lock
    _local = threading.local()
    WRITE_LOCK = threading.RLock()
    _migrations_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def write_telemetry(c: PgConnection, table: str, values: dict, *, attempt_id: str | None = None) -> None:
    """Execute one telemetry INSERT or UPDATE against the given table."""
    if table not in ("events", "llm_attempts", "llm_calls") or not all(k.isidentifier() for k in values):
        raise ValueError("invalid_telemetry_destination")
    parameters = tuple(values.values())
    if attempt_id is None:
        fields = ",".join(values)
        placeholders = ",".join("?" for _ in values)
        statement = f"INSERT INTO {table} ({fields}) VALUES ({placeholders})"
    else:
        if table != "llm_attempts":
            raise ValueError("invalid_telemetry_update")
        assignments = ",".join(f"{field}=?" for field in values)
        statement = f"UPDATE llm_attempts SET {assignments} WHERE id=?"
        parameters += (attempt_id,)
    c.execute(statement, parameters)


_INDEPENDENT_STATEMENTS = {
    "set_setting": ("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"),
    "reset_setting": "DELETE FROM settings WHERE key=?",
    "insert_link": "INSERT INTO links (src, dst, rel) VALUES (?,?,?) ON CONFLICT DO NOTHING",
    "insert_subnet": "INSERT INTO subnets (id, class_key, label, created_at) VALUES (?,?,?,?)",
    "insert_artifact": (
        "INSERT INTO artifacts (id, kind, class_key, env, title, body, "
        "preconditions, version, supersedes, author_id, status, created_at, "
        "valid_from, valid_until, pre_json, subnet_id, source_task_id, "
        "origin, beacon_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
    ),
}


def commit_independent_write(operation: str, parameters: Sequence) -> int:
    """Run one of a fixed set of small, self-contained statements and commit it.

    The former SQLite build additionally tried to prove that *only* this
    statement's own direct effects changed the database, to safely reuse a
    cached read snapshot afterwards (see the removed commit-witness machinery
    in git history). Postgres gives every reader its own MVCC snapshot, so
    that proof no longer has a reason to exist; this just executes and commits.
    """
    statement = _INDEPENDENT_STATEMENTS[operation]
    with independent_transaction() as c:
        return c.execute(statement, parameters).rowcount


@contextmanager
def independent_transaction(*, atomic_stage: bool = False) -> Iterator[PgConnection]:
    """Commit an existing application operation on its caller's connection."""
    c = connect()
    if atomic_stage or c.in_transaction or c.atomic_depth:
        with atomic() as stage:
            yield stage
        return
    # Roll back only a transaction this block opened; an enclosing one belongs to its caller.
    owned = not c.in_transaction and not c.atomic_depth
    if owned:
        c.execute("BEGIN")
    try:
        yield c
    except BaseException:
        if owned and c.in_transaction:
            c.rollback()
        raise
    if owned:
        c.commit()


@contextmanager
def atomic() -> Iterator[PgConnection]:
    """Commit a durable stage and all its learning effects together."""
    # Do not wait for a pool slot while holding the writer lock. A thread
    # already holding a connection may need this lock before it can return it.
    c = connect()
    with WRITE_LOCK:
        depth = c.atomic_depth
        if getattr(_local, "readonly", None) is not None:
            raise RuntimeError("mutation_in_read_only_snapshot")
        outer = depth == 0 and not c.in_transaction
        savepoint = "era_stage_" + str(depth)
        if outer:
            c.execute("BEGIN IMMEDIATE")
        else:
            # A caller may catch a nested stage's failure and continue its own
            # transaction. Roll back that failed stage, not merely its receipt.
            c.execute("SAVEPOINT " + savepoint)
        c.atomic_depth += 1
        try:
            yield c
        except BaseException:
            c.atomic_depth -= 1
            if outer:
                c.rollback()
            else:
                c.execute("ROLLBACK TO SAVEPOINT " + savepoint)
                c.execute("RELEASE SAVEPOINT " + savepoint)
            raise
        else:
            c.atomic_depth -= 1
            if outer:
                c.commit()
            else:
                c.execute("RELEASE SAVEPOINT " + savepoint)


@contextmanager
def read_only_snapshot(path: str | Path) -> Iterator[PgConnection]:
    """Open a dedicated read-only transaction against the active root's schema.

    ``path`` must equal ``config.DB_PATH``, the same per-root identifier used
    to derive the schema name elsewhere; this keeps existing callers (which
    compare it against declared learning-root manifests) unchanged.
    """
    selected = Path(path).resolve()
    if selected != config.DB_PATH.resolve() or getattr(_local, "readonly", None) is not None:
        raise ValueError("read_only_database_selection_conflict")
    schema = _schema_name(selected)
    settings = pg.settings_from_env()
    raw = pg.checkout(settings)
    connection = PgConnection(raw, schema=schema, settings=settings)
    try:
        connection.execute("BEGIN")
        connection._raw.execute(pg.READ_ONLY_SNAPSHOT_SQL)
        _local.readonly = connection
        yield connection
    finally:
        _local.readonly = None
        connection.close()


def ensure_ready() -> None:
    """Apply pending migrations for the selected core before opening a host adapter."""
    connect()


def connect() -> PgConnection:
    """Acquire a completely initialized connection or leave no cached handle."""
    readonly = getattr(_local, "readonly", None)
    if readonly is not None:
        return readonly
    try:
        return _connect()
    except BaseException:
        close()
        raise


def _ensure_migrated(raw: psycopg.Connection, schema: str) -> None:
    """Run this root's `core` schema migrations to head, at most once per process per schema."""
    with _migrations_lock:
        pg.advisory_lock(raw, f"era-migrate:{schema}")
        try:
            from alembic import command
            from alembic.config import Config

            migrations_dir = Path(__file__).parent / "migrations"
            cfg = Config(str(migrations_dir / "alembic.ini"))
            cfg.set_main_option("script_location", str(migrations_dir))
            os.environ["ERA_PG_SCHEMA"] = schema
            try:
                command.upgrade(cfg, "head")
            finally:
                os.environ.pop("ERA_PG_SCHEMA", None)
        finally:
            raw.execute("SELECT pg_advisory_unlock(%s)", (_advisory_key(f"era-migrate:{schema}"),))


def _advisory_key(key: str) -> int:
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF


def _connect() -> PgConnection:
    """Return one Postgres connection per daemon request thread.

    `ThreadingHTTPServer` really executes simultaneous terminal calls. Each
    thread owns a connection checked out of the shared pool for its whole
    lifetime (mirroring the old one-SQLite-connection-per-thread model), while
    WRITE_LOCK protects the read-modify-write sections that must be atomic
    within this process.
    """
    config.ensure_dirs()
    path = str(config.DB_PATH.resolve())
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", "") == path and (not conn.closed or conn.atomic_depth or conn.in_transaction):
        return conn
    if conn is not None:
        close()
    settings = pg.settings_from_env()
    schema = _schema_name(Path(path))
    raw = pg.checkout(settings)
    try:
        from .pg_schema import legacy_profile_schema, profile_identity
        from .schema_readiness import require_ready

        legacy = legacy_profile_schema(Path(path))
        if legacy and raw.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (legacy,)).fetchone():
            raise RuntimeError("ambiguous_legacy_profile_requires_owner_migration")
        present = raw.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (schema,)).fetchone()
        if not present and (Path(path).parent / "owner-learning.json").is_file():
            raise RuntimeError("declared_learning_schema_missing")
        with WRITE_LOCK:
            if not present:
                _ensure_migrated(raw, schema)
            elif raw.execute("SELECT 1 FROM pg_class WHERE relnamespace=to_regnamespace(%s) AND relname='alembic_version'", (schema,)).fetchone():
                if raw.execute(f'SELECT version_num FROM "{schema}".alembic_version').fetchall() == [("0001",)]:
                    prior = PgConnection(raw, schema=schema, settings=settings)
                    require_ready(prior, prior=True)
                    _ensure_migrated(raw, schema)
        connection = PgConnection(raw, schema=schema, settings=settings)
        require_ready(connection, allow_frozen=True)
        if legacy:
            identity = profile_identity(Path(path))
            if not present:
                connection.execute("INSERT INTO meta(key,value) VALUES('profile_identity',?) ON CONFLICT DO NOTHING", (identity,))
            binding = connection.execute("SELECT value FROM meta WHERE key='profile_identity'").fetchone()
            if not binding or binding[0] != identity:
                raise RuntimeError("ambiguous_legacy_profile_requires_owner_migration")
    except BaseException:
        pg.release(raw, settings)
        raise
    _local.conn, _local.path = connection, path
    return connection


def _bind[R: Records](cls: type[R]) -> Callable[[], R]:
    def bound() -> R:
        return cls(connect())

    bound.__doc__ = f"Bind {cls.__name__} to the calling thread's connection and active transaction."
    return bound


owner_profile = _bind(OwnerProfile)
task_reports = _bind(TaskReports)
memory_rows = _bind(MemoryRows)
weight_records = _bind(WeightRecords)
practice_records = _bind(PracticeRecords)
lifecycle_records = _bind(LifecycleRecords)
trajectory_records = _bind(TrajectoryRecords)
borrow_records = _bind(BorrowRecords)
operation_records = _bind(OperationRecords)
mutation_op_records = _bind(MutationOpRecords)
condense_records = _bind(CondenseRecords)
verifier_records = _bind(VerifierRecords)
heartbeat_records = _bind(HeartbeatRecords)
judge_records = _bind(JudgeRecords)
fa_records = _bind(FaRecords)
long_experience_records = _bind(LongExperienceRecords)
artifact_writes = _bind(ArtifactWrites)
envs_records = _bind(HarnessRecords)
mindset_records = _bind(MindsetRecords)
polygon_records = _bind(ExerciseRecords)
provenance_records = _bind(LineageRecords)
beacon_relations_records = _bind(RelationRecords)
query_practice_records = _bind(PracticeDeliveryRecords)
network_owner_records = _bind(NetworkAdmissionRecords)
standalone_session_records = _bind(SessionRecords)
usage_records = _bind(UsageRecords)


def fts_status() -> dict:
    """Observable state of the reserve-path candidate index."""
    return fts_index.status(connect())


def fts_candidates(
    query: str,
    *,
    class_key: str = "",
    exclude_class: str = "",
    kinds: tuple | list = (),
    statuses: tuple | list = (),
    limit: int = 256,
    eligible: Callable[[dict], bool] | None = None,
) -> list[dict]:
    """Return a bounded lexical candidate pool, best match first."""
    return fts_index.candidates(
        connect(), query, class_key=class_key, exclude_class=exclude_class, kinds=kinds, statuses=statuses, limit=limit, eligible=eligible
    )


def integrity_check() -> dict:
    """Count dangling references between core tables."""
    return integrity.orphaned_references(connect())


def probe_existing() -> bool:
    """Check a cached core connection before accepting another host operation."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        return False
    return bool(conn.probe_idle())


def close() -> None:
    """Close the calling thread's database connection and remove its cached handle."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None
    _local.path = ""


@contextmanager
def document_read() -> Iterator[LongExperienceRecords]:
    """Read authorization, source binding and delivered bytes in one snapshot."""
    c = connect()
    if c.in_transaction:
        yield LongExperienceRecords(c)
        return
    with c:
        c.execute(pg.READ_ONLY_SNAPSHOT_SQL)
        yield LongExperienceRecords(c)


def new_id(prefix: str) -> str:
    """Generate a prefixed identifier for a new Era record."""
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def now() -> float:
    """Return wall-clock time in Unix seconds for persisted events."""
    return time.time()


def log(kind: str, ref: str = "", detail: Any = "") -> None:
    # Attach call provenance to the event automatically.
    """Append a timestamped event with its reference and detail."""
    if isinstance(detail, dict):
        from ..foundation import runtime

        who = runtime.caller()
        if who.get("client") and "клиент" not in detail:
            detail = {**detail, "клиент": who["client"]}
    detail = safe(detail)
    d = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
    with independent_transaction() as c:
        write_telemetry(c, "events", dict(at=now(), kind=safe(kind), ref=safe(ref), detail=d))


def row_to_dict(r: pg.Row | None) -> dict | None:
    """Convert a fetched row into a mapping, preserving a missing row."""
    return dict(r) if r is not None else None


def ensure_author(author_id: str, name: str, kind: str) -> str:
    """Register the author if absent and return the supplied author ID."""
    c = connect()
    c.execute("INSERT INTO authors (id, name, kind) VALUES (?,?,?) ON CONFLICT (id) DO NOTHING", (author_id, name, kind))
    c.commit()
    return author_id
