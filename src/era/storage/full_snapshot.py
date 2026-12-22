"""Memory-only PostgreSQL snapshots.

Use owner backup for resumable sessions and their journals. The file hash
covers the entire dump. The logical digest covers the sorted non-journal
tables, with display names hashed separately, excluding target-only snapshot
flags and physical profile binding. Restore only trusted operator archives.
"""

from __future__ import annotations
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import re
import uuid
import tempfile
import time

from era.storage import database as db
from era.storage import pg
from era.storage.pg_schema import schema_name as _schema_name, profile_identity, legacy_profile_schema
from era.storage.schema_readiness import require_ready
from ..foundation.runtime_io import canonical

FORMAT = "era.full-snapshot.v3"
# These are execution journals, never sources of ranking, graph or practice.
JOURNALS = {
    "operations",
    "tasks",
    "client_sessions",
    "borrows",
    "borrow_deliveries",
    "borrow_contexts",
    "events",
    "llm_calls",
    "llm_attempts",
    "metric_snapshots",
    "gate_requests",
    "snapshots",
    "trajectory_plans",
    "trajectory_observations",
}


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _authorship(conn: pg.PgConnection) -> str:
    people = {table: sorted((tuple(r) for r in conn.execute(f"SELECT id,name FROM {table}")), key=canonical) for table in ("authors", "agents")}
    return hashlib.sha256(canonical(people).encode()).hexdigest()


def _logical(conn: pg.PgConnection) -> str:
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema() AND table_type='BASE TABLE' ORDER BY table_name"
        )
        if r[0] not in JOURNALS
    ]
    state = {}
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        columns = [
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=? ORDER BY ordinal_position", (table,)
            )
        ]
        rows = [dict(zip(columns, r)) for r in conn.execute("SELECT * FROM " + quoted)]
        if table in ("authors", "agents"):
            for row in rows:
                row.pop("name", None)
        if table == "meta":
            rows = [
                r
                for r in rows
                if r["key"] not in {"snapshot_effective_time", "snapshot_frozen", "snapshot_identity_ids", "profile_identity", "owner_journal_head"}
            ]
        state[table] = {"columns": columns, "rows": sorted(rows, key=canonical)}
    return hashlib.sha256(canonical(state).encode()).hexdigest()


def _pg_dump(schema: str, settings: dict, destination: Path) -> None:
    env = _client_env(settings)
    subprocess.run(
        [
            "pg_dump",
            "--host",
            str(settings["host"]),
            "--port",
            str(settings["port"]),
            "--username",
            str(settings["user"]),
            "--dbname",
            str(settings["dbname"]),
            "--schema",
            schema,
            "--snapshot",
            settings["exported_snapshot"],
            "--strict-names",
            "--format",
            "custom",
            "--file",
            str(destination),
        ],
        env=env,
        check=True,
        capture_output=True,
    )


def _client_env(settings: dict) -> dict[str, str]:
    return {**os.environ, "PGPASSWORD": str(settings["password"]), "PGSSLMODE": str(settings["sslmode"]), "PGCONNECT_TIMEOUT": str(settings["connect_timeout"])}


def _pg_restore(archive: Path, source_schema: str, stage: str, settings: dict) -> None:
    """Load under an unpublished, random staging name in one transaction.

    Executing the SQL and renaming the original schema in *one* transaction
    prevents a partially loaded owner from ever becoming visible. An occupied
    name or a concurrent creator causes the entire transaction to roll back.
    """
    if not all(re.fullmatch(r"[a-z0-9_]{1,63}", value) for value in (source_schema, stage)):
        raise ValueError("invalid_restore_schema")
    env = _client_env(settings)
    with tempfile.TemporaryDirectory(prefix="era-restore-") as work:
        script = Path(work) / "load.sql"
        subprocess.run(
            ["pg_restore", "--no-owner", "--no-acl", "--exit-on-error", "--file", str(script), str(archive)], env=env, check=True, capture_output=True
        )
        subprocess.run(
            [
                "psql",
                "-X",
                "--no-password",
                "--set",
                "ON_ERROR_STOP=1",
                "--single-transaction",
                "--host",
                str(settings["host"]),
                "--port",
                str(settings["port"]),
                "--username",
                str(settings["user"]),
                "--dbname",
                str(settings["dbname"]),
                "--file",
                str(script),
                "--command",
                f'ALTER SCHEMA "{source_schema}" RENAME TO "{stage}"',
            ],
            env=env,
            check=True,
            capture_output=True,
        )


def create(destination: str | Path, *, frozen: bool = True, effective_time: float | None = None) -> dict:
    """Dump the root's schema with `pg_dump`; no credentials or host configuration files copied."""
    if type(frozen) is not bool:
        raise ValueError("invalid_snapshot_frozen")
    epoch = time.time() if effective_time is None else effective_time
    if type(epoch) not in (int, float) or not math.isfinite(epoch) or epoch <= 0:
        raise ValueError("invalid_snapshot_effective_time")
    target = Path(destination).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".era-snapshot-") as scratch:
        staging = Path(scratch) / "snapshot"
        manifest = _write_snapshot(staging, frozen, epoch)
        with (staging / "manifest.json").open("rb+") as stream:
            os.fsync(stream.fileno())
        if target.exists():
            raise FileExistsError(target)
        if os.name == "posix":
            _sync_directory(staging)
        staging.rename(target)
        if os.name == "posix":
            _sync_directory(target.parent)
    return {**manifest, "path": str(target), "database_path": str(target / "memory.pgdump")}


def _sync_directory(directory: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        raise NotImplementedError("directory_sync_not_supported")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_snapshot(target: Path, frozen: bool, epoch: float) -> dict:
    archive = target / "memory.pgdump"
    with db.WRITE_LOCK:
        source = db.connect()
        if source.in_transaction:
            raise RuntimeError("Snapshot requires a committed publication barrier")
        settings = pg.settings_from_env()
        with source:
            source.execute(pg.READ_ONLY_SNAPSHOT_SQL)
            require_ready(source, allow_frozen=True)
            settings["exported_snapshot"] = source.execute("SELECT pg_export_snapshot()").required_row()[0]
            digest = _logical(source)
            people = _authorship(source)
            target.mkdir(parents=True, exist_ok=False)
            _pg_dump(source.schema, settings, archive)
    manifest = {
        "schema": FORMAT,
        "database": "memory.pgdump",
        "source_schema": source.schema,  # the Postgres schema name baked into the pg_dump archive
        "frozen": bool(frozen),
        "schema_version": db.SCHEMA_VERSION,
        "effective_time": epoch,
        "logical_sha256": digest,
        "authorship_sha256": people,
        "file_sha256": _sha(archive),
        "identity_rule": "all_authors_and_agents",
        "journal_tables": sorted(JOURNALS),
    }
    (target / "manifest.json").write_text(canonical(manifest) + "\n", encoding="utf-8")
    return manifest


def _validated_snapshot(snapshot: str | Path) -> tuple[dict, bytes]:
    root = Path(snapshot).resolve()
    manifest_path = root / "manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if (
        manifest.get("schema") != FORMAT
        or manifest.get("database") != "memory.pgdump"
        or type(manifest.get("frozen")) is not bool
        or type(manifest.get("effective_time")) not in (int, float)
        or not math.isfinite(manifest["effective_time"])
        or manifest["effective_time"] <= 0
        or manifest.get("schema_version") != db.SCHEMA_VERSION
        or not isinstance(manifest.get("source_schema"), str)
        or not re.fullmatch(r"[a-z0-9_]{1,63}", manifest["source_schema"])
    ):
        raise ValueError("invalid_snapshot_manifest")
    archive = root / "memory.pgdump"
    if _sha(archive) != manifest["file_sha256"]:
        raise ValueError("snapshot_hash_mismatch")
    if manifest_path.read_bytes() != manifest_bytes:
        raise ValueError("snapshot_changed_during_validation")
    return manifest, manifest_bytes


def validate(snapshot: str | Path) -> dict:
    """Validate the snapshot manifest and archive hash and return the manifest.

    Unlike the SQLite build, this cannot also recompute `logical_sha256`
    without restoring the archive into a scratch schema first (`pg_dump`
    output is not directly queryable); callers that need that guarantee
    should `restore()` into a throwaway schema and check `_logical` there.
    """
    return _validated_snapshot(snapshot)[0]


def restore(snapshot: str | Path, destination: str | Path) -> dict:
    """Restore into a brand-new Postgres schema only; never replace a live profile implicitly."""
    source = Path(snapshot).resolve()
    manifest, manifest_bytes = _validated_snapshot(source)
    target = Path(destination).resolve()
    settings = pg.settings_from_env()
    schema = _schema_name(target)
    original = manifest["source_schema"]
    stage = "era_restore_" + uuid.uuid4().hex
    raw = pg.checkout(settings)
    staged = False
    try:
        # pg_restore creates the original name. Never issue it against a
        # database where that name is already live, even for a new destination.
        names = [original, schema, stage]
        legacy = legacy_profile_schema(target)
        if legacy:
            names.append(legacy)
        exists = raw.execute("SELECT 1 FROM pg_namespace WHERE nspname=ANY(%s)", (names,)).fetchone()
        if exists:
            raise FileExistsError("restore_requires_vacant_source_and_target_schemas")
        _pg_restore(source / "memory.pgdump", original, stage, settings)
        staged = True
        conn = pg.PgConnection(raw, schema=stage, settings=settings)
        with conn:
            require_ready(conn, allow_frozen=True)
            if _logical(conn) != manifest["logical_sha256"]:
                raise ValueError("restored_memory_hash_mismatch")
            if _authorship(conn) != manifest.get("authorship_sha256"):
                raise ValueError("restored_authorship_mismatch")
            if validate(source) != manifest or (source / "manifest.json").read_bytes() != manifest_bytes:
                raise ValueError("snapshot_changed_during_restore")
            conn.execute("DELETE FROM meta WHERE key IN ('profile_identity','snapshot_identity_ids')")
            control = {"snapshot_frozen": "1" if manifest["frozen"] else "0", "snapshot_effective_time": str(float(manifest["effective_time"]))}
            if legacy:
                control["profile_identity"] = profile_identity(target)
            for k, v in control.items():
                conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
            conn.execute(f'ALTER SCHEMA "{stage}" RENAME TO "{schema}"')
        staged = False
    finally:
        try:
            if staged and not raw.closed:
                raw.execute(f'DROP SCHEMA IF EXISTS "{stage}" CASCADE')
        finally:
            pg.release(raw, settings)
    return {**manifest, "database_path": str(target), "schema": schema}


def is_frozen() -> bool:
    """Read the active database's frozen-snapshot marker."""
    return db.operation_records().is_frozen()
