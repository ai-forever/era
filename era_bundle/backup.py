"""Back up a stopped Era owner and restore it at its original absolute path.

The owner's core memory lives in Postgres, not under --data-root (see
docs/ru/postgres-migration.md); a backup that only archived --data-root would
silently miss it. This dumps the root's `core` schema with `pg_dump` and
bundles it alongside the local files, restoring both together. It shells out
to the `pg_dump`/`pg_restore`/`psql` client binaries and reads the `ERA_PG_*`
connection variables directly, rather than importing `era.storage.pg`: this
script is meant to run with a bare interpreter, before any venv with
`psycopg` installed necessarily exists.
"""

import argparse
import ctypes

try:
    import fcntl
except ImportError:
    raise SystemExit("mlspace_backup.py runs on Linux x86_64 only (ML Space or another Linux host).")
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile

from .preflight import check
from .version import ROOT

sys.dont_write_bytecode = True

POSTGRES_MEMBER = "postgres/core.dump"
POSTGRES_SCHEMA_MEMBER = "postgres/schema.txt"
_PG_ENV_VARS = ("ERA_PG_HOST", "ERA_PG_USER", "ERA_PG_PASSWORD", "ERA_PG_DBNAME")
_SCHEMA_NAME = re.compile(r"^[a-zA-Z0-9_]{1,63}$")


def check_binding(profile, expected):
    config = json.loads((profile / "owner-session.json").read_text())
    if config.get("schema") != "era-standalone-session-v1" or any(
        config.get(field) != str(expected / child)
        for field, child in (("data_root", ""), ("learning_root", "learning"), ("runtime_root", "runtime"), ("journal_root", "journals"))
    ):
        raise ValueError("Restore to the original absolute --data-root from the owner configuration.")


def _pg_settings():
    """Read the Postgres connection settings this backup/restore uses, failing clearly if absent."""
    missing = [name for name in _PG_ENV_VARS if not os.environ.get(name)]
    if missing:
        raise ValueError("Postgres connection variables required for a complete backup: " + ",".join(missing))
    return dict(
        host=os.environ["ERA_PG_HOST"],
        port=os.environ.get("ERA_PG_PORT") or "5432",
        user=os.environ["ERA_PG_USER"],
        password=os.environ["ERA_PG_PASSWORD"],
        dbname=os.environ["ERA_PG_DBNAME"],
    )


def _schema_for(root):
    """The `core` schema name for this --data-root, using era's own derivation.

    era.storage.pg_schema has no heavy dependency (just era.foundation.config,
    pathlib and hashlib), so importing it does not require psycopg to be
    installed, unlike era.storage.pg/database.
    """
    sys.path.insert(0, str(ROOT / "src"))
    from era.storage.pg_schema import schema_name

    return schema_name((root / "learning" / "era.db").resolve())


def _session_schema(root, profile):
    """Derive the same session journal as AutonomyCore without loading the driver."""
    namespace = json.loads((profile / "owner-session.json").read_text(encoding="utf-8"))["namespace"]
    key = root / "journals" / hashlib.sha256(namespace.encode()).hexdigest()[:24] / "session-journal"
    return "host_session_" + hashlib.sha256(str(key.resolve()).encode()).hexdigest()[:24]


def _pg_client_env(settings):
    return {**os.environ, "PGPASSWORD": settings["password"], "PGSSLMODE": os.environ.get("ERA_PG_SSLMODE") or "require"}


def _pg_dump_schema(schema, settings, destination, journal=None):
    subprocess.run(
        [
            "pg_dump",
            "--host",
            settings["host"],
            "--port",
            str(settings["port"]),
            "--username",
            settings["user"],
            "--dbname",
            settings["dbname"],
            "--schema",
            schema,
            *(["--schema", journal] if journal else []),
            "--strict-names",
            "--format",
            "custom",
            "--file",
            str(destination),
        ],
        env=_pg_client_env(settings),
        check=True,
        capture_output=True,
    )
    toc = subprocess.run(["pg_restore", "--list", str(destination)], env=_pg_client_env(settings), check=True, capture_output=True, text=True).stdout
    for selected, required in [(schema, ("meta", "tasks", "artifacts", "alembic_version", "environments", "harnesses"))] + (
        [(journal, ("events", "tasks", "sessions", "journal_meta", "standalone_task_limits"))] if journal else []
    ):
        if any(f" TABLE {selected} {table} " not in toc for table in required):
            raise ValueError("Backup is missing required tables in the selected schema.")


def _pg_restore_schema(archive, source_schema, target_schema, settings):
    if source_schema != target_schema:
        raise ValueError("Restore requires the original owner binding.")
    env = _pg_client_env(settings)
    subprocess.run(
        [
            "pg_restore",
            "--host",
            settings["host"],
            "--port",
            str(settings["port"]),
            "--username",
            settings["user"],
            "--dbname",
            settings["dbname"],
            "--no-owner",
            "--single-transaction",
            "--exit-on-error",
            str(archive),
        ],
        env=env,
        check=True,
        capture_output=True,
    )


def _pg_schema_exists(schema, settings):
    env = _pg_client_env(settings)
    result = subprocess.run(
        [
            "psql",
            "--host",
            settings["host"],
            "--port",
            str(settings["port"]),
            "--username",
            settings["user"],
            "--dbname",
            settings["dbname"],
            "--tuples-only",
            "--no-align",
            "--command",
            f"SELECT 1 FROM information_schema.schemata WHERE schema_name='{schema}'",
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() == "1"


def regular_member(member):
    name = PurePosixPath(member.name)
    if name.as_posix() in (POSTGRES_MEMBER, POSTGRES_SCHEMA_MEMBER):
        if not member.isfile():
            raise ValueError(f"{name.as_posix()} must be a regular file.")
        return member
    if (
        not name.parts
        or name.parts[0] != "memory"
        or ".." in name.parts
        or not (member.isdir() or member.isfile())
        or (len(name.parts) == 1 and not member.isdir())
    ):
        raise ValueError("Only regular files and directories under memory/, or the postgres/ dump, are supported.")
    return member


def backup(root, archive):
    check_binding(root, root)
    if archive.is_relative_to(root):
        raise ValueError("Choose an archive path outside the live profile.")
    sidecar = archive.with_name(archive.name + ".sha256")
    if os.path.lexists(archive) or os.path.lexists(sidecar):
        raise ValueError("Choose a new archive filename.")
    schema = _schema_for(root)
    settings = _pg_settings()
    lock_fd = os.open(root / "owner.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Close the active Era owner before taking a cold backup.") from None
        with tempfile.NamedTemporaryFile(dir=archive.parent, prefix=".era-backup-") as out:
            with tempfile.TemporaryDirectory(dir=archive.parent, prefix=".era-pgdump-") as scratch:
                dump = Path(scratch) / "core.dump"
                journal = _session_schema(root, root)
                if not _pg_schema_exists(journal, settings):
                    if (root / "session-binding.json").exists() or (root / "result-commitments").exists():
                        raise ValueError("Owner's session journal is missing.")
                    journal = None
                _pg_dump_schema(schema, settings, dump, journal)
                schema_file = Path(scratch) / "schema.txt"
                schema_file.write_text(schema, encoding="ascii")
                with tarfile.open(fileobj=out, mode="w:gz") as tar:
                    tar.add(root, arcname="memory", filter=regular_member)
                    tar.add(dump, arcname=POSTGRES_MEMBER, filter=regular_member)
                    tar.add(schema_file, arcname=POSTGRES_SCHEMA_MEMBER, filter=regular_member)
            out.flush()
            out.seek(0)
            digest = hashlib.file_digest(out, "sha256").hexdigest()
            with tempfile.NamedTemporaryFile(dir=archive.parent, prefix=".era-sha256-") as receipt:
                receipt.write((digest + "\n").encode("ascii"))
                receipt.flush()
                os.fsync(out.fileno())
                os.fsync(receipt.fileno())
                # Publish both completed files without replacing earlier backups.
                os.link(out.name, archive)
                try:
                    os.link(receipt.name, sidecar)
                except BaseException:
                    if archive.exists() and os.path.samestat(archive.stat(), os.fstat(out.fileno())):
                        archive.unlink()
                    raise
    return digest


def restore(root, archive):
    if os.path.lexists(root):
        raise ValueError("Restore into an absent --data-root; the existing profile is preserved.")
    target_schema = _schema_for(root)
    settings = _pg_settings()
    if _pg_schema_exists(target_schema, settings):
        raise ValueError(f"Postgres schema {target_schema!r} already exists; restore into a schema-less root.")
    receipt = archive.with_name(archive.name + ".sha256").read_text(encoding="utf-8").split()
    with archive.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        if not receipt or receipt[0] != digest:
            raise ValueError("The selected archive does not match its SHA-256 receipt.")
        source.seek(0)
        with tempfile.TemporaryDirectory(dir=root.parent, prefix=".era-restore-") as tmp:
            with tarfile.open(fileobj=source, mode="r:gz") as tar:
                members = []
                for member in tar:
                    regular_member(member)
                    members.append(member)
                present = {PurePosixPath(m.name).as_posix() for m in members}
                if not {POSTGRES_MEMBER, POSTGRES_SCHEMA_MEMBER} <= present:
                    raise ValueError(f"Archive is missing {POSTGRES_MEMBER}; it predates the Postgres migration and cannot restore memory.")
                for member in members:
                    tar.extract(member, tmp, filter="data")
            staged = Path(tmp) / "memory"
            check_binding(staged, root)
            dump = Path(tmp) / "postgres" / "core.dump"
            # The dump's own embedded schema name is whatever the source root
            # produced; pg_restore always recreates it under that name first.
            source_schema = (Path(tmp) / "postgres" / "schema.txt").read_text(encoding="ascii").strip()
            if not _SCHEMA_NAME.match(source_schema):
                raise ValueError("Archive's recorded schema name is not a valid Postgres identifier.")
            journal = _session_schema(root, staged)
            if _pg_schema_exists(journal, settings):
                raise ValueError("Target owner journal already exists.")
            toc = subprocess.run(["pg_restore", "--list", str(dump)], env=_pg_client_env(settings), check=True, capture_output=True, text=True).stdout
            if (staged / "session-binding.json").exists() and f" TABLE {journal} events " not in toc:
                raise ValueError("Refusing to restore an owner without its session journal.")
            _pg_restore_schema(dump, source_schema, target_schema, settings)
            # Linux/glibc renameat2 publishes atomically and preserves any
            # destination created concurrently, including an empty directory.
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            if rename(-100, os.fsencode(staged), -100, os.fsencode(root), 1) != 0:
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error), str(root))
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        check(args.data_root)
        # Resolve parent only. An existing symlink archive cannot be overwritten.
        archive = args.archive.parent.resolve(strict=True) / args.archive.name
        root = args.data_root.resolve()
        digest = (backup if args.operation == "backup" else restore)(root, archive)
    except (OSError, ValueError, EOFError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"{exc}\n")
    print(f"{args.operation} complete: {digest}")


if __name__ == "__main__":
    main()
