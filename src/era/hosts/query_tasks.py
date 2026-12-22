"""Query task state, journal events and the task-level operations of the query protocol."""

from __future__ import annotations
from typing import TypedDict

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import time

from era.retrieval.query_request import _optional_budget
from era.retrieval.query_response import _number
from ..foundation.autonomy_journal import canonical, cleaned, digest, _label
from ..foundation.operation_metrics import stage
from ..foundation.task_status import QueryTaskState, TaskOutcome
from ..storage.query_operations import QueryOperations
from ..storage.query_receipts import QueryReceiptStore, QueryReceipts
from .autonomy import AutonomyService, CoreBackend
from .query_backends import JournalOnlyBackend, QuerySelectionBackend
from .query_catalog import QueryCatalogBackend
from era.retrieval.query_types import QueryContext, QueryLimits, QueryTask, wire_object
from .session_contracts import MAX_TASK_SECONDS

PROTOCOL = "era-query-v2"
MAX_QUERIES = 12
MAX_ROUNDS = 2


class _QueryEventReceipt(TypedDict):
    event_id: str
    sha256: str
    replayed: bool


def _integer(value: object, minimum: int, maximum: int, name: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid_" + name)
    return value


class QueryTasks(AutonomyService):
    """Opens query-only tasks and keeps their evidence, context revisions and receipts in the journal."""

    def __init__(
        self, root: str | Path, namespace: str, backend: CoreBackend | JournalOnlyBackend | None = None, *, query_backend: QuerySelectionBackend | None = None
    ) -> None:
        super().__init__(root, namespace, backend)
        self.operations = QueryOperations(self.db)
        self.receipts: QueryReceiptStore = QueryReceipts(self.db)
        self.query_backend = query_backend or QueryCatalogBackend(self.root / "query-catalog-v2.json", namespace)
        # The era-query-v2 tables are created up front with the rest of the
        # session journal's schema (era.storage.session_journal); no separate
        # DDL/version check is needed here anymore.

    @contextmanager
    def _query_transaction(self, *, write: bool = True) -> Iterator[None]:
        # Run external selection only after committing the reservation.
        with ExitStack() as held:
            if write:
                with stage("db_wait", retries=0):
                    held.enter_context(self.lock)
                    self.db.execute("BEGIN")
            else:
                held.enter_context(self.lock)
                self.db.execute("BEGIN")
            with stage("db_hold" if write else "db_read"):
                try:
                    yield
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                    raise

    def _prior_qevent(self, event_id: str, sid: str, task_key: str, kind: str, body: dict[str, object]) -> _QueryEventReceipt | None:
        old = self.db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        if old:
            if old["digest"] != digest(body) or old["session_id"] != sid or old["task_key"] != task_key or old["kind"] != kind:
                raise ValueError("event_idempotency_conflict")
            return {"event_id": event_id, "sha256": old["chain"], "replayed": True}
        return None

    def _qevent(self, event_id: str, sid: str, task_key: str, kind: str, body: dict[str, object]) -> _QueryEventReceipt:
        # Called only inside the query transaction; unlike _event this must not
        # commit an inner transaction before task/request state is saved.
        _label(event_id, "event_id")
        body = cleaned(body)
        old = self._prior_qevent(event_id, sid, task_key, kind, body)
        if old is not None:
            return old
        prior = self.db.execute("SELECT chain FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        previous = prior[0] if prior else "0" * 64
        chain = digest({"previous": previous, "event_id": event_id, "session_id": sid, "task_key": task_key, "kind": kind, "body": body})
        self.db.execute(
            "INSERT INTO events(event_id,session_id,task_key,kind,body,digest,previous,chain,created) VALUES(?,?,?,?,?,?,?,?,?)",
            (event_id, sid, task_key, kind, canonical(body), digest(body), previous, chain, time.time()),
        )
        return {"event_id": event_id, "sha256": chain, "replayed": False}

    def _is_query_task(self, sid: object, key: object) -> bool:
        return self.db.execute("SELECT 1 FROM query_tasks_v2 WHERE session_id=? AND task_key=?", (sid, key)).fetchone() is not None

    def _query_task(self, sid: str, key: str, *, active: bool = True) -> QueryTask:
        self._session(sid)
        row = self.db.execute("SELECT body FROM query_tasks_v2 WHERE session_id=? AND task_key=?", (sid, key)).fetchone()
        if not row:
            raise ValueError("query_task_not_opened")
        task = json.loads(row[0])
        if active and task["state"] != "running":
            raise PermissionError("query_task_not_running")
        return task

    def _put_query_task(self, task: QueryTask) -> None:
        self.db.execute(
            "INSERT INTO query_tasks_v2 VALUES(?,?,?) ON CONFLICT(session_id,task_key) DO UPDATE SET body=excluded.body",
            (task["session_id"], task["task_key"], canonical(wire_object(task))),
        )

    def _expire_context(self, task: QueryTask, *, persist: bool = True) -> QueryTask:
        now = time.time()
        expired = [name for name, entry in task["evidence"].items() if now >= entry["expires_at"]]
        if expired:
            for name in expired:
                del task["evidence"][name]
            task["context_revision"] += 1
            if persist:
                self._put_query_task(task)
                self._qevent(
                    "query-expiry:" + digest([task["task_id"], task["context_revision"]]),
                    task["session_id"],
                    task["task_key"],
                    "query_context_expired",
                    {"context_revision": task["context_revision"], "expired": sorted(expired)},
                )
        return task

    @staticmethod
    def _context(task: QueryTask) -> QueryContext:
        facts: dict[str, object] = {}
        capabilities: dict[str, bool] = {}
        for item in task["evidence"].values():
            if item["kind"] == "capability":
                # Both approved setup and observation paths enforce boolean capabilities.
                value = item["value"]
                if not isinstance(value, bool):
                    raise ValueError("invalid_capability_evidence")
                capabilities[item["name"]] = value
            else:
                facts[item["name"]] = item["value"]
        return {
            "protocol_version": PROTOCOL,
            "task_id": task["task_id"],
            "session_id": task["session_id"],
            "task_key": task["task_key"],
            "context_revision": task["context_revision"],
            "environment_revision": task["environment_revision"],
            "facts": facts,
            "capabilities": capabilities,
            "evidence_refs": sorted({e["event_id"] for e in task["evidence"].values()}),
            "deadline": task["deadline"],
            "limits": task["limits"],
            "state": task["state"],
        }

    def open_task_v2(
        self,
        session_id: str,
        task_key: str,
        text: str,
        deadline: float,
        *,
        max_queries: int = MAX_QUERIES,
        max_clarification_rounds: int = MAX_ROUNDS,
        max_response_budget: int | None = None,
        max_total_response_tokens: int | None = None,
    ) -> QueryContext:
        """Open a query-only task or return its existing context for the same intent, deadline and limits."""
        self._session(session_id)
        _label(task_key, "task_key")
        if not isinstance(text, str) or not text.strip() or len(text) > 100000:
            raise ValueError("invalid_query_task_intent")
        _number(deadline, "deadline")
        limits: QueryLimits = {
            "max_queries": _integer(max_queries, 1, MAX_QUERIES, "max_queries"),
            "max_clarification_rounds": _integer(max_clarification_rounds, 0, MAX_ROUNDS, "max_clarification_rounds"),
            "max_response_budget": _optional_budget(max_response_budget, "max_response_budget"),
            "max_total_response_tokens": _optional_budget(max_total_response_tokens, "max_total_response_tokens"),
        }
        identity = digest({"text": text, "deadline": deadline, "limits": limits})
        with self._query_transaction():
            old = self.db.execute("SELECT body FROM query_tasks_v2 WHERE session_id=? AND task_key=?", (session_id, task_key)).fetchone()
            if old:
                task: QueryTask = json.loads(old[0])
                if task["open_digest"] != identity:
                    raise ValueError("query_task_idempotency_conflict")
                return self._context(self._expire_context(task))
            if self.db.execute("SELECT 1 FROM tasks WHERE session_id=? AND task_key=?", (session_id, task_key)).fetchone():
                raise ValueError("task_protocol_conflict")
            now = time.time()
            if not now < deadline <= now + MAX_TASK_SECONDS:
                raise ValueError("query_task_deadline_out_of_bounds")
            task = {
                "protocol_version": PROTOCOL,
                "session_id": session_id,
                "task_key": task_key,
                "task_id": "query-task:" + digest([self.namespace, session_id, task_key]),
                "open_digest": identity,
                "intent_sha256": digest(text),
                "deadline": deadline,
                "limits": limits,
                "context_revision": 0,
                "environment_revision": "",
                "evidence": {},
                "state": QueryTaskState.RUNNING.value,
                "queries": 0,
                "response_tokens": 0,
            }
            self._put_query_task(task)
            self._qevent(
                "query-open:" + digest([self.namespace, session_id, task_key]),
                session_id,
                task_key,
                "query_task_opened",
                {k: v for k, v in task.items() if k != "evidence"},
            )
            return self._context(task)

    def context_v2(self, session_id: str, task_key: str) -> QueryContext:
        """Return the current task revision, observed evidence and query limits."""
        with self._query_transaction(write=False):
            task = self._query_task(session_id, task_key)
            now = time.time()
            if all(now < entry["expires_at"] for entry in task["evidence"].values()):
                return self._context(task)
        # Expiry mutates evidence. Read again after obtaining the writer slot
        # so a concurrent observation can refresh the previously expired fact.
        with self._query_transaction():
            task = self._expire_context(self._query_task(session_id, task_key))
            return self._context(task)

    def query_task_status_v2(self, session_id: str, task_key: str) -> dict:
        """Inspect a saved task without reopening it or authorizing old guidance."""
        with self.lock:
            self._session(session_id, active=False)
            row = self.db.execute("SELECT body FROM query_tasks_v2 WHERE session_id=? AND task_key=?", (session_id, task_key)).fetchone()
            if not row:
                raise ValueError("query_task_not_opened")
            task = json.loads(row[0])
            return {
                "protocol_version": PROTOCOL,
                "session_id": session_id,
                "task_key": task_key,
                "task_id": task["task_id"],
                "state": task["state"],
                "deadline": task["deadline"],
                "deadline_expired": time.time() >= task["deadline"],
                "terminal_outcome": task.get("terminal_outcome"),
                "context_revision": task["context_revision"],
                "authorizes_action": False,
            }

    def query_status_v2(self, session_id: str, task_key: str, request_id: str | None = None) -> dict:
        """Read saved operations, including closed tasks, from a single journal snapshot."""
        with self._query_transaction(write=False):
            task = self.query_task_status_v2(session_id, task_key)
            if request_id is not None:
                _label(request_id, "request_id")
            rows = self.receipts.status(session_id, task_key, request_id)
            return {
                "schema": "era-query-status-v1",
                "task": task,
                "operations": rows,
                "recovery_required": any(r["recovery_required"] for r in rows),
                "automatic_retry_permitted": False,
                "authorizes_action": False,
            }

    def query_receipt_v2(self, session_id: str, task_key: str, request_id: str) -> dict:
        """Return retained metadata only; historical bodies stay in the owner journal.

        An evidence-only wrapper around stale guidance would still expose the
        old action/applicability flags. Current guidance uses the existing
        freshness-checked delivery/reference path instead.
        """
        with self.lock:
            status = self.query_status_v2(session_id, task_key, request_id)
            return {**status["operations"][0], "session_id": session_id, "task_key": task_key, "evidence_only": True, "authorizes_action": False}

    def close_query_task_v2(self, session_id: str, task_key: str, event_id: str, outcome: str = "unknown") -> dict:
        """Close the task with its reported outcome and return the durable closure receipt."""
        reported = TaskOutcome.parse(outcome)
        outcome = reported.value
        body = {"outcome_claim": outcome, "verified": False}
        with self._query_transaction(write=False):
            task = self._query_task(session_id, task_key, active=False)
            if task.get("terminal_outcome"):
                if task["terminal_outcome"] != outcome:
                    raise ValueError("query_task_terminal_outcome_conflict")
                _label(event_id, "event_id")
                receipt = self._prior_qevent(event_id, session_id, task_key, "query_task_closed_v2", body)
                if receipt is not None:
                    return {"receipt": receipt, "state": task["state"], "task_success_verified": False}
        with self._query_transaction():
            task = self._query_task(session_id, task_key, active=False)
            if task.get("terminal_outcome") and task["terminal_outcome"] != outcome:
                raise ValueError("query_task_terminal_outcome_conflict")
            receipt = self._qevent(event_id, session_id, task_key, "query_task_closed_v2", body)
            task["state"] = reported.closed_state().value
            task["terminal_outcome"] = outcome
            self._put_query_task(task)
            return {"receipt": receipt, "state": task["state"], "task_success_verified": False}
