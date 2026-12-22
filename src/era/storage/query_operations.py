"""Durable reservations for external selection. The caller owns the transaction."""

from collections.abc import Iterator
import json

from .pg import PgConnection as Connection
from .pg import Row

from ..foundation.autonomy_journal import canonical, cleaned


class QueryOperations:
    def __init__(self, connection: Connection) -> None:
        self.db = connection

    def lookup(self, session: str, task: str, request: str) -> Row | None:
        """Read the stored operation reservation for the exact session, task and request."""
        return self.db.execute("SELECT * FROM query_operations_v2 WHERE session_id=? AND task_key=? AND request_id=?", (session, task, request)).fetchone()

    def reserve(self, prepared: dict) -> dict:
        """Insert a pending claim with its owner token inside the caller’s transaction."""
        if not self.db.in_transaction:
            raise RuntimeError("query_reservation_requires_transaction")
        payload = prepared["request"]
        query_id = prepared["query_id"]
        receipt = {
            "schema": "era-query-operation-receipt-v1",
            "operation_id": query_id,
            "query_id": query_id,
            "state": "pending",
            "automatic_retry_permitted": False,
            "logical_queries": 1,
            "dispatch_reserved": True,
            "provider_attempts": None,
            "accounting_state": "dispatch_outcome_not_yet_known",
        }
        body = {"request": cleaned(payload), "request_digest": prepared["request_digest"], "owner_token": prepared["owner_token"], "receipt": receipt}
        self.db.execute(
            "INSERT INTO query_operations_v2 VALUES(?,?,?,?,?,?,?)",
            (payload["session_id"], payload["task_key"], payload["request_id"], prepared["request_digest"], query_id, "pending", canonical(body)),
        )
        return receipt

    def pending(self, query_id: str, owner: str | None) -> dict | None:
        """Return an unresolved operation only if its saved owner matches."""
        row = self.db.execute("SELECT state,body FROM query_operations_v2 WHERE query_id=?", (query_id,)).fetchone()
        if row and row["state"] == "pending":
            operation = json.loads(row["body"])
            if operation.get("owner_token") == owner:
                return operation
        return None

    def save_proof(self, query_id: str, owner: str, encoded: str, checksum: str) -> None:
        """Persist the encoded selection proof and checksum inside the caller’s transaction."""
        if not self.db.in_transaction:
            raise RuntimeError("query_proof_requires_transaction")
        self.db.execute("INSERT INTO query_selection_proofs_v2 VALUES(?,?,?,?)", (query_id, owner, encoded, checksum))

    def finish(self, query_id: str, state: str, operation: dict) -> None:
        """Store the final receipt and checked transition to completed or failed."""
        if not self.db.in_transaction or state not in {"completed", "failed"}:
            raise RuntimeError("invalid_query_operation_transition")
        self.db.execute("UPDATE query_operations_v2 SET state=?,body=? WHERE query_id=?", (state, canonical(operation), query_id))

    def clarification_used(self, session: str, task: str, parent: str) -> bool:
        """Check saved responses and reservations for an existing clarification of the parent query."""
        for row in self.db.execute("SELECT response FROM query_requests_v2 WHERE session_id=? AND task_key=?", (session, task)):
            if json.loads(row[0]).get("parent_query_id") == parent:
                return True
        reserved = self.db.execute("SELECT state,body FROM query_operations_v2 WHERE session_id=? AND task_key=?", (session, task))
        for state, body in reserved:
            child = json.loads(body)
            if child["request"].get("parent_query_id") != parent:
                continue
            # A rejected FA action produced no child answer. Unknown dispatches keep their branch.
            reason = child["receipt"].get("reason", "")
            rejected = reason.startswith("invalid_fa_") or reason in {
                "fa_read_requires_unique_admitted_ids",
                "fa_selection_requires_prior_body_read",
                "duplicate_fa_selection",
                "unsupported_fa_action",
                "fa_reasoning_turn_limit",
                "fa_incomplete_inventory",
                "fa_context_would_omit_history",
                "insufficient_independent_reading_budget",
                "fa_invalid_response_or_input",
            }
            if state != "failed" or not rejected:
                return True
        return False

    def dialogue(self, session: str, task: str) -> Iterator[tuple[dict, dict]]:
        """Yield stored query responses and their corresponding requests for the bound task."""
        rows = self.db.execute(
            "SELECT r.response,o.body FROM query_requests_v2 r LEFT JOIN query_operations_v2 o "
            "ON o.query_id=r.query_id WHERE r.session_id=? AND r.task_key=? ORDER BY r.rowid",
            (session, task),
        )
        for response, body in rows:
            yield json.loads(response), json.loads(body)["request"] if body else {}
