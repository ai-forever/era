"""Storage, cross-process idempotency, and atomic writes for the owner journal."""

from __future__ import annotations
from pathlib import Path
from collections.abc import Callable, Iterator

from contextlib import contextmanager
import json
import threading
import time

from ..foundation.autonomy_journal import canonical, cleaned, digest, _label
from ..foundation.runtime_io import write_json
from . import pg_namespace
from .pg_schema import schema_name
from .session_integrity import require_task_links, verify_chain

_DDL = (
    "CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,path TEXT NOT NULL UNIQUE)",
    "CREATE TABLE IF NOT EXISTS project_bindings(id TEXT PRIMARY KEY,path TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,body TEXT NOT NULL,state TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS tasks(session_id TEXT,task_key TEXT,body TEXT NOT NULL,state TEXT NOT NULL,PRIMARY KEY(session_id,task_key))",
    "CREATE TABLE IF NOT EXISTS events(seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,event_id TEXT UNIQUE NOT NULL,"
    "session_id TEXT NOT NULL,task_key TEXT NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL,"
    "digest TEXT NOT NULL,previous TEXT NOT NULL,chain TEXT NOT NULL,created DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS stages(id TEXT PRIMARY KEY,payload_hash TEXT NOT NULL,state TEXT NOT NULL,"
    "result TEXT NOT NULL DEFAULT '{}',error TEXT NOT NULL DEFAULT '',owner TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS journal_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)",
    # era-query-v2 protocol tables (formerly era.storage.query_schema), kept on
    # the same journal connection/schema as the rest of the session journal.
    "CREATE TABLE IF NOT EXISTS query_tasks_v2(session_id TEXT,task_key TEXT,body TEXT NOT NULL,PRIMARY KEY(session_id,task_key))",
    "CREATE TABLE IF NOT EXISTS query_requests_v2(session_id TEXT,task_key TEXT,request_id TEXT,"
    "request_digest TEXT NOT NULL,query_id TEXT UNIQUE NOT NULL,response TEXT NOT NULL,"
    "rowid BIGINT GENERATED ALWAYS AS IDENTITY,PRIMARY KEY(session_id,task_key,request_id))",
    "CREATE TABLE IF NOT EXISTS query_operations_v2(session_id TEXT,task_key TEXT,request_id TEXT,"
    "request_digest TEXT NOT NULL,query_id TEXT UNIQUE NOT NULL,state TEXT NOT NULL,body TEXT NOT NULL,"
    "PRIMARY KEY(session_id,task_key,request_id))",
    "CREATE TABLE IF NOT EXISTS query_selection_proofs_v2(query_id TEXT PRIMARY KEY,owner_token TEXT NOT NULL,body TEXT NOT NULL,body_sha256 TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS events_session_task_kind ON events(session_id,task_key,kind)",
    """CREATE OR REPLACE VIEW blocking_stages AS
        SELECT s.* FROM stages s WHERE s.state NOT IN ('complete','not_dispatched','owner_interrupted') AND NOT (
            s.state='unknown' AND EXISTS (SELECT 1 FROM events e
                WHERE e.event_id='hold:'||s.id AND e.kind='publication_held'
                    AND (e.body::json)->>'operation_id'=s.id
                    AND (e.body::json)->>'stage_hash'=s.payload_hash))""",
)


class SessionJournal:
    """Owns the journal connection and its transaction boundary.

    One Postgres schema per journal root (formerly one SQLite file per root),
    created idempotently on first open.
    """

    def __init__(self, path: str | Path) -> None:
        self.lock = threading.RLock()
        self.db = pg_namespace.open_namespace_schema("host_session", str(Path(path).resolve()), list(_DDL))
        self._verified: tuple[int, str, str] | None = None
        self._core: str | None = None
        self._receipts: Path | None = None
        self._revalidate = False

    def ensure_owner_connection(self) -> None:
        """Probe idle sockets only. Revalidate both sides of the binding on reconnect."""
        if self._core is None or self._receipts is None:
            return
        from . import database
        from .schema_readiness import require_ready

        with self.lock:
            self._revalidate |= self.db.probe_idle()
            self._revalidate |= database.probe_existing()
            if self._revalidate:
                self._verified = None
                core = database.connect()
                require_ready(core)
                if self._core != core.schema:
                    raise RuntimeError("journal_core_binding_changed")
                self.verify()
                self._revalidate = False

    @property
    def core_schema(self) -> str:
        """Return the schema bound by the owner at startup, independent of process defaults."""
        if self._core is None:
            raise RuntimeError("owner_core_schema_not_bound")
        return self._core

    def ensure_limits(self, database: Path, binding: Path) -> None:
        """Bind this task journal to a complete core. A legacy float cannot prove the original deadline."""
        self._core = schema_name(database)
        self._receipts = binding.parent / "result-commitments"
        with self.transaction():
            typ = self.db.execute(
                "SELECT data_type FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='standalone_task_limits' AND column_name='deadline'"
            ).fetchone()
            if not typ:
                if self.db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
                    raise RuntimeError("standalone_limits_missing")
                self.db.execute(
                    "CREATE TABLE standalone_task_limits(session_id TEXT,task_key TEXT,deadline DOUBLE PRECISION NOT NULL,"
                    "request_hash TEXT NOT NULL,query_hash TEXT,PRIMARY KEY(session_id,task_key))"
                )
            elif typ[0] == "real":
                if self.db.execute("SELECT 1 FROM standalone_task_limits LIMIT 1").fetchone():
                    raise RuntimeError("standalone_legacy_deadlines_require_original_requests")
                self.db.execute("ALTER TABLE standalone_task_limits ALTER COLUMN deadline TYPE DOUBLE PRECISION")
            elif typ[0] != "double precision":
                raise RuntimeError("unsupported_deadline_type")
            self._check_generation()
            require_task_links(self.db, self._core, binding)

    def _check_generation(self) -> None:
        if self._core is None:
            return
        checkpoint = self.db.execute(f"""SELECT value FROM "{self._core}".meta WHERE key='owner_journal_head'""").fetchone()
        tip = self.db.execute("SELECT chain FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        if (checkpoint[0] if checkpoint else None) != (tip[0] if tip else None):
            raise RuntimeError("journal_core_generation_mismatch")

    def _lock_writes(self) -> None:
        self.db.execute("SELECT pg_advisory_xact_lock(?)", (pg_namespace._advisory_key(self.db.schema),))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Serialize journal access and commit or roll back the outermost transaction."""
        with self.lock:
            if self.db.in_transaction:
                self._lock_writes()
                yield
            else:
                self.db.execute("BEGIN")
                try:
                    self._lock_writes()
                    yield
                except BaseException:
                    self.db.rollback()
                    raise
                else:
                    self.db.commit()

    def append(self, event_id: str, session_id: str, task_key: str, kind: str, body: dict) -> dict:
        """Append a hash-chained event. An exact replay returns its receipt; conflicting content raises ValueError."""
        _label(event_id, "event_id")
        body = cleaned(body)
        with self.transaction():
            self._check_generation()
            existing = self.db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
            if existing:
                if existing["digest"] != digest(body) or existing["session_id"] != session_id or existing["task_key"] != task_key or existing["kind"] != kind:
                    raise ValueError("event_idempotency_conflict")
                return {"event_id": event_id, "seq": existing["seq"], "sha256": existing["chain"], "replayed": True}
            if kind == "task_result":
                prior = self.db.execute(
                    "SELECT * FROM events WHERE session_id=? AND task_key=? AND kind='task_result' ORDER BY seq LIMIT 1", (session_id, task_key)
                ).fetchone()
                if prior:
                    if prior["digest"] != digest(body):
                        raise ValueError("task_result_already_recorded")
                    return {"event_id": prior["event_id"], "seq": prior["seq"], "sha256": prior["chain"], "replayed": True}
            last = self.db.execute("SELECT chain FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            previous = last[0] if last else "0" * 64
            chain = digest({"previous": previous, "event_id": event_id, "session_id": session_id, "task_key": task_key, "kind": kind, "body": body})
            cursor = self.db.execute(
                "INSERT INTO events(event_id,session_id,task_key,kind,body,digest,previous,chain,created) VALUES(?,?,?,?,?,?,?,?,?)",
                (event_id, session_id, task_key, kind, canonical(body), digest(body), previous, chain, time.time()),
            )
            head = canonical([cursor.lastrowid, chain])
            self.db.execute("INSERT INTO journal_meta VALUES('chain_tip',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (head,))
            if self._core is not None:
                self.db.execute(
                    f"""INSERT INTO "{self._core}".meta VALUES('owner_journal_head',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (chain,)
                )
            return {"event_id": event_id, "seq": cursor.lastrowid, "sha256": chain, "replayed": False}

    def initialize_schema(self, check_compatibility: Callable[[], None]) -> None:
        """Check compatibility; the schema itself is already created by `__init__`."""
        with self.transaction():
            check_compatibility()
            self.db.execute("INSERT INTO journal_meta VALUES('event_revision','0') ON CONFLICT DO NOTHING")
            self.db.execute("""CREATE OR REPLACE FUNCTION bump_event_revision() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN UPDATE journal_meta SET value=(value::bigint+1)::text WHERE key='event_revision'; RETURN NULL; END $$""")
            self.db.execute(
                "CREATE OR REPLACE TRIGGER events_changed AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON events "
                "FOR EACH STATEMENT EXECUTE FUNCTION bump_event_revision()"
            )

    def check_compatibility(self) -> None:
        """Refuse unsupported shared journals before any reader can mutate them.

        AutonomyService and QueryService use the same physical journal. The
        schema is fixed DDL applied idempotently by `open_namespace_schema`,
        so there is no drifting on-disk layout left to check here (unlike the
        old SQLite build, which could find an older or foreign file at the
        same path).
        """
        return

    def verify(self) -> dict:
        """Verify the ordered event chain and return its final digest. Raise RuntimeError if a stored link or digest is inconsistent."""
        with self.transaction():
            self._check_generation()
            tip = self.db.execute("SELECT seq,chain FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            values = {r[0]: r[1] for r in self.db.execute("SELECT key,value FROM journal_meta WHERE key IN ('chain_tip','event_revision')")}
            if values.get("chain_tip") != (canonical([tip[0], tip[1]]) if tip else None):
                raise RuntimeError("session_journal_incomplete")
            current = (tip[0] if tip else 0, tip[1] if tip else "0" * 64, values.get("event_revision", ""))
            if current[2] and self._verified == current:
                return {"status": "verified", "last_chain": current[1]}
            result = verify_chain(self.db)
            self._verified = current
            return result

    def session(self, session_id: str, active: bool = True) -> dict:
        """Read the bound session. Reject an unknown session or an inactive one when active is required."""
        with self.lock:
            row = self.db.execute("SELECT body,state FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not row:
            raise ValueError("session_not_activated")
        if active and row["state"] == "OFF":
            raise PermissionError("session_deactivated")
        return json.loads(row["body"])

    def task(self, session_id: str, task_key: str, *, active: bool = True) -> dict:
        """Read the task in its bound session and include the durable task state."""
        with self.lock:
            self.session(session_id, active=active)
            row = self.db.execute("SELECT body,state FROM tasks WHERE session_id=? AND task_key=?", (session_id, task_key)).fetchone()
        if not row:
            raise ValueError("task_not_started")
        return json.loads(row["body"]) | {"state": row["state"]}

    def save_task(self, session_id: str, task_key: str, body: dict, state: str) -> None:
        """Persist task contents and state; reject a conflicting final report or interrupted task transition."""
        body = dict(body)
        body.pop("state", None)
        with self.transaction():
            old = self.db.execute("SELECT body,state FROM tasks WHERE session_id=? AND task_key=?", (session_id, task_key)).fetchone()
            if old and old["state"] == "interrupted" and state != "interrupted":
                raise ValueError("task_interrupted")
            prior = json.loads(old[0]) if old else {}
            if prior.get("report") and body.get("report") != prior["report"]:
                raise ValueError("task_result_already_recorded")
            self.db.execute(
                "INSERT INTO tasks VALUES(?,?,?,?) ON CONFLICT(session_id,task_key) DO UPDATE SET body=excluded.body,state=excluded.state",
                (session_id, task_key, canonical(cleaned(body)), state),
            )

    def stage_report(
        self,
        session_id: str,
        task_key: str,
        event_id: str,
        report: dict,
        *,
        learning: bool,
        append: Callable[[str, str, str, str, dict], dict],
        publish: bool | None = None,
    ) -> tuple[dict, str]:
        """Store the task result and transition together; preserve a published replay."""
        with self.transaction():
            task = self.task(session_id, task_key)
            if task["state"] == "interrupted":
                raise ValueError("task_interrupted")
            if task.get("pending_begin") or not isinstance(task.get("task_id"), str) or not task["task_id"].strip():
                raise ValueError("task_not_started")
            if self._core is not None and not self.db.execute(f'SELECT 1 FROM "{self._core}".tasks WHERE id=?', (task["task_id"],)).fetchone():
                raise RuntimeError("journal_core_tasks_disagree")
            if self._receipts is not None:
                self._receipts.mkdir(exist_ok=True)
                marker = self._receipts / (digest([session_id, task_key]) + ".json")
                expected = digest(cleaned(report))
                if marker.exists():
                    if json.loads(marker.read_text(encoding="utf8")) != expected:
                        raise ValueError("task_result_already_recorded")
                else:
                    write_json(marker, expected)
            receipt = append(event_id, session_id, task_key, "task_result", report)
            if task["state"] == "published":
                return receipt, "published"
            state = "experience_staged" if learning else "control_complete"
            # Explicit approval can promote a staged report. A missing flag
            # must neither imply consent nor undo already persisted consent.
            task["publish_requested"] = bool(task.get("publish_requested") or publish)
            self.save_task(session_id, task_key, {**task, "report": report}, state)
            return receipt, state

    def commit_publication(
        self, session_id: str, task_key: str, operation_id: str, result: dict, *, append: Callable[[str, str, str, str, dict], dict]
    ) -> None:
        """Persist the exact core result with its event inside one journal transaction."""
        with self.transaction():
            task = self.task(session_id, task_key)
            self.save_task(session_id, task_key, {**task, "publication": result}, "published")
            append(operation_id, session_id, task_key, "FA_publication", result)
