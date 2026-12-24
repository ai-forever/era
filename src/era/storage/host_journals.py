"""Postgres-backed journals used by the Codex hook, practice journal and configuration inspector."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import pg_namespace
from .owner_profile import stored_root_is_frozen
from .pg import PgConnection, READ_ONLY_SNAPSHOT_SQL

_QUERY_PRACTICE_DDL = (
    "CREATE TABLE IF NOT EXISTS bindings(id TEXT PRIMARY KEY,body TEXT NOT NULL,body_hash TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS applications(id TEXT PRIMARY KEY,effect_key TEXT NOT NULL UNIQUE,"
    "binding_id TEXT NOT NULL,body TEXT NOT NULL,body_hash TEXT NOT NULL,"
    "state TEXT NOT NULL,result TEXT NOT NULL DEFAULT '{}')",
    "CREATE TABLE IF NOT EXISTS capture_proofs(id TEXT PRIMARY KEY,body TEXT NOT NULL,body_hash TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS borrow_adjudications(borrow_id TEXT PRIMARY KEY,capture_id TEXT NOT NULL,state TEXT NOT NULL)",
)

_HOOK_QUEUE_DDL = (
    "CREATE TABLE IF NOT EXISTS event_queue(event_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL,first_capture_id TEXT NOT NULL, state TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS captures("
    "capture_id TEXT PRIMARY KEY, event_id TEXT NOT NULL,"
    "outcome TEXT NOT NULL, signed_body TEXT NOT NULL,"
    "raw_event BYTEA NOT NULL, captured_at DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS forwarding("
    "event_id TEXT NOT NULL, ordinal INTEGER NOT NULL,"
    "signed_event TEXT NOT NULL, approvals_sha256 TEXT NOT NULL,"
    "state TEXT NOT NULL, receipt TEXT,"
    "PRIMARY KEY(event_id,ordinal))",
)


def open_query_practice_journal(path: Path) -> PgConnection:
    """Open the cross-thread practice journal, creating its schema if needed."""
    return pg_namespace.open_namespace_schema("host_query_practice", str(Path(path).resolve()), list(_QUERY_PRACTICE_DDL))


def open_hook_queue(path: Path) -> PgConnection:
    """Open a hook journal whose logical root the host has already checked."""
    return pg_namespace.open_namespace_schema("host_hooks", str(Path(path).resolve()), list(_HOOK_QUEUE_DDL))


snapshot_frozen = stored_root_is_frozen


class ConfigurationJournal:
    """Lazy reads from the single journal snapshot used to check a model change."""

    def __init__(self, db: PgConnection) -> None:
        self.db = db
        self.tables = {r[0] for r in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema()")}

    def query_tasks(self) -> Iterator[str]:
        """Return persisted query tasks in the database's original iteration order."""
        if "query_tasks_v2" in self.tables:
            for (body,) in self.db.execute("SELECT body FROM query_tasks_v2"):
                yield body

    def has_blocking_stage(self) -> bool:
        """Check for a blocking operation if this schema has the stage table."""
        return "blocking_stages" in self.tables and self.db.execute("SELECT 1 FROM blocking_stages LIMIT 1").fetchone() is not None

    def has_other_task_state(self, closed_states: tuple[str, ...]) -> bool:
        """Check for a task outside the terminal caller's permitted closed states."""
        # A change of owner configuration affects every session and every
        # policy, including earlier FA-only sessions and elapsed deadlines
        # that have not yet been explicitly closed.
        if (
            "fa_tasks" in self.tables
            and self.db.execute("SELECT 1 FROM fa_tasks WHERE state IS NULL OR state NOT IN ('completed','closed','interrupted') LIMIT 1").fetchone()
        ):
            return True
        if "tasks" not in self.tables:
            return False
        params = ",".join("?" for _ in closed_states)
        return (
            self.db.execute(
                f"SELECT 1 FROM tasks WHERE state IS NULL OR (state NOT IN ({params}) "
                "AND NOT (state='experience_staged' AND COALESCE(body::jsonb->>'closed_without_learning','') <> '')) LIMIT 1",
                closed_states,
            ).fetchone()
            is not None
        )

    def has_reserved_report(self) -> bool:
        """A reserved network publication requires a matching durable receipt."""
        return (
            "network_publications" in self.tables and self.db.execute("SELECT 1 FROM network_publications WHERE receipt IS NULL LIMIT 1").fetchone() is not None
        )

    def has_pending_query(self) -> bool:
        """Check whether a journaled query operation still awaits a result."""
        return (
            "query_operations_v2" in self.tables and self.db.execute("SELECT 1 FROM query_operations_v2 WHERE state='pending' LIMIT 1").fetchone() is not None
        )

    def terminal_dispatches(self) -> Iterator[str]:
        """Return persisted model dispatch records when present."""
        if "terminal_dispatches" in self.tables:
            for (body,) in self.db.execute("SELECT body FROM terminal_dispatches"):
                yield body


@contextmanager
def configuration_journal(path: Path) -> Iterator[ConfigurationJournal]:
    """Keep ordered configuration checks in one read-only journal snapshot."""
    db = pg_namespace.open_namespace_schema("host_session", str(Path(path).resolve()), [])
    try:
        db.execute("BEGIN")
        db._raw.execute(READ_ONLY_SNAPSHOT_SQL)
        yield ConfigurationJournal(db)
    finally:
        db.close()
