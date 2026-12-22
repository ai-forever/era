"""Query service with journaled terminal dispatches and MCP cancellation."""

from __future__ import annotations


import json
from pathlib import Path
import threading
import time


from .autonomy import CoreBackend, digest
from .query_service import JournalOnlyBackend, QuerySelectionBackend, QueryService


_MCP_QUERY_CALL = threading.local()


class TerminalQueryService(QueryService):
    """Persist physical admission across close/off and process boundaries.

    These hooks are owner-only, not public actions. Admission is the ordering
    boundary: an admitted call may finish after cancellation; it is never
    silently treated as free and its response is still checked before delivery.
    """

    def __init__(
        self,
        root: str | Path,
        namespace: str,
        backend: CoreBackend | JournalOnlyBackend | None = None,
        *,
        query_backend: QuerySelectionBackend | None = None,
    ) -> None:
        super().__init__(root, namespace, backend, query_backend=query_backend)
        with self.lock, self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS terminal_dispatches("
                "request_id TEXT PRIMARY KEY,session_id TEXT NOT NULL,"
                "task_key TEXT NOT NULL,query_id TEXT NOT NULL,body TEXT NOT NULL)"
            )

    def _admit_terminal_dispatch(self, sid: str, key: str, query_id: str, owner: str, record: dict) -> None:
        from ..models.model_runtime import ModelRuntimeError as TerminalRuntimeError

        with self._query_transaction():
            cancellation = getattr(_MCP_QUERY_CALL, "cancellation", None)
            if cancellation is not None and cancellation.cancelled.is_set():
                raise TerminalRuntimeError("fa_operation_cancelled")
            try:
                task = self._query_task(sid, key)
                row = self.db.execute("SELECT state,body FROM query_operations_v2 WHERE query_id=?", (query_id,)).fetchone()
                if row is None or row["state"] != "pending" or json.loads(row["body"]).get("owner_token") != owner:
                    raise PermissionError("query_operation_not_owned")
            except (ValueError, PermissionError):
                raise TerminalRuntimeError("fa_operation_cancelled") from None
            if not time.time() < record["deadline"] <= task["deadline"]:
                raise TerminalRuntimeError("fa_deadline_exceeded")
            body = {name: record[name] for name in ("request_id", "operation_id", "logical_operation_id", "request_sha256", "deadline", "model")}
            if "backend" in record:
                body["backend"] = record["backend"]
            if body["logical_operation_id"] != query_id:
                raise ValueError("terminal_admission_operation_mismatch")
            body.update(
                schema="era-terminal-dispatch-admission-v1",
                session_id=sid,
                task_key=key,
                query_id=query_id,
                state="admitted",
                admitted_at=time.time(),
                provider_attempts=None,
                cost_usd=None,
                accounting_state="execution_pending",
            )
            # Never reuse an admitted physical identity, even if an earlier
            # process vanished before it reached the network.
            self.db.execute("INSERT INTO terminal_dispatches VALUES(?,?,?,?,?)", (body["request_id"], sid, key, query_id, json.dumps(body, sort_keys=True)))

    def _finish_terminal_dispatch(self, sid: str, key: str, query_id: str, record: dict) -> None:
        with self._query_transaction():
            row = self.db.execute(
                "SELECT body FROM terminal_dispatches WHERE request_id=? AND session_id=? AND task_key=? AND query_id=?",
                (record["request_id"], sid, key, query_id),
            ).fetchone()
            if row is None:
                raise ValueError("terminal_admission_missing")
            body = json.loads(row["body"])
            for name in ("operation_id", "logical_operation_id", "request_sha256", "deadline", "model"):
                if body[name] != record[name]:
                    raise ValueError("terminal_admission_identity_mismatch")
            if body.get("backend") != record.get("backend"):
                raise ValueError("terminal_admission_identity_mismatch")
            state = (
                "completed"
                if record.get("execution_state") == "completed"
                else (
                    "settled"
                    if record["cost_status"] == "settled"
                    else ("not_dispatched" if record["provider_attempts"] == 0 and record["provider_dispatches"] == 0 else "unknown")
                )
            )
            if body["state"] in {"completed", "settled", "not_dispatched"}:
                fields = ("cost_usd", "actual_micro_usd", "provider_attempts", "provider_dispatches", "provider_receipts", "accounting_state")
                if body["state"] != state or any(body.get(k) != record.get(k) for k in fields):
                    raise ValueError("terminal_admission_finalization_conflict")
                return
            body.update(
                state=state,
                provider_attempts=record["provider_attempts"],
                cost_usd=record["cost_usd"],
                accounting_state=record["accounting_state"],
                provider_dispatches=record["provider_dispatches"],
                actual_micro_usd=record.get("actual_micro_usd"),
                provider_receipts=record["provider_receipts"],
            )
            if type(record.get("response_available")) is bool:
                body["response_available"] = record["response_available"]
            self.db.execute("UPDATE terminal_dispatches SET body=? WHERE request_id=?", (json.dumps(body, sort_keys=True), record["request_id"]))

    def _interrupt_mcp_query(self, sid: str, key: str, request_id: str, query_id: str, owner: str) -> None:
        """Durably close only the operation validated by this MCP invocation."""
        with self._query_transaction():
            row = self.db.execute(
                "SELECT body FROM query_operations_v2 WHERE session_id=? AND task_key=? AND request_id=? AND query_id=? AND state='pending'",
                (sid, key, request_id, query_id),
            ).fetchone()
            if row is None or json.loads(row["body"]).get("owner_token") != owner:
                return
            # Unlike a public action this is an already bound host cancellation.
            # Preserve an existing terminal outcome (including an earlier close).
            row = self.db.execute("SELECT body FROM query_tasks_v2 WHERE session_id=? AND task_key=?", (sid, key)).fetchone()
            if row is None:
                return
            task = json.loads(row["body"])
            if task.get("terminal_outcome"):
                return
            event_id = "mcp-cancel:" + digest([self.namespace, sid, key, request_id, query_id, owner])
            self._qevent(event_id, sid, key, "query_task_closed_v2", {"outcome_claim": "interrupted", "verified": False})
            task.update(state="interrupted", terminal_outcome="interrupted")
            self._put_query_task(task)

    def _pending_terminal_dispatches(self, sid: str, key: str | None = None) -> list[dict]:
        sql, args = "SELECT body FROM terminal_dispatches WHERE session_id=?", [sid]
        if key is not None:
            sql += " AND task_key=?"
            args.append(key)
        return [body for row in self.db.execute(sql, args) if (body := json.loads(row["body"]))["state"] in {"admitted", "unknown"}]

    def close_query_task_v2(self, session_id: str, task_key: str, event_id: str, outcome: str = "unknown") -> dict:
        """Close the task and include the remaining terminal dispatches in the receipt."""
        with self.lock:
            result = super().close_query_task_v2(session_id, task_key, event_id, outcome)
            return {**result, "pending_dispatches": self._pending_terminal_dispatches(session_id, task_key)}

    def off(self, session_id: str) -> dict:
        """Deactivate the session and report any pending terminal dispatches."""
        with self.lock:
            result = super().off(session_id)
            return {**result, "pending_dispatches": self._pending_terminal_dispatches(session_id)}

    def status(self, session_id: str) -> dict:
        """Read the session status together with its pending terminal dispatches."""
        with self.lock:
            return {**super().status(session_id), "pending_dispatches": self._pending_terminal_dispatches(session_id)}
