"""Read and write completed query receipts on the service's existing transaction."""

import json
from .pg import PgConnection, Row
from typing import Any, Protocol


class QueryReceiptStore(Protocol):
    def replay(self, session: str, task: str, request: str, digest: str) -> dict[str, Any] | None:
        """Return the exact completed response of an active task, checking request identity."""
        ...

    def status(self, session_id: str, task_key: str, request_id: str | None) -> list[dict[str, Any]]:
        """Return historical receipt metadata using the caller's read snapshot."""
        ...

    def save(self, session: str, task: str, request: str, digest: str, query: str, response: str) -> None:
        """Add the serialized response inside the caller's write transaction."""
        ...

    def response(self, session: str, task: str, query: str) -> dict[str, Any]:
        """Load a response for its bound task or raise PermissionError."""
        ...


def _operation_view(operation: Row | None, response: dict[str, Any] | None) -> dict[str, Any]:
    """A status read is never a delivery or a new permission to dispatch."""
    if operation is not None:
        body = json.loads(operation["body"])
        receipt = body["receipt"]
        request_id, request_digest = operation["request_id"], operation["request_digest"]
        query_id = operation["query_id"]
    else:
        if response is None:
            raise ValueError("query_operation_not_found")
        receipt = {
            "schema": "era-query-operation-receipt-v1",
            "operation_id": response["query_id"],
            "query_id": response["query_id"],
            "state": "completed",
            "automatic_retry_permitted": False,
            "logical_queries": 1,
            "dispatch_reserved": False,
            "provider_attempts": response["counts"].get("provider_attempts"),
            "accounting_state": "local_selection_completed",
            "response_sha256": response["response_sha256"],
        }
        request_id, request_digest = response["request_id"], response["request_digest"]
        query_id = response["query_id"]
    unresolved = receipt["state"] == "pending"
    return {
        "query_id": query_id,
        "request_id": request_id,
        "request_digest": request_digest,
        "state": receipt["state"],
        "receipt": receipt,
        "response_available": response is not None,
        "recovery_required": unresolved,
        # Local selection state/counts are not authoritative provider
        # accounting. The runtime retains the physical-call receipts.
        "external_outcome": "UNKNOWN" if receipt.get("dispatch_reserved") else "NOT_DISPATCHED",
        "automatic_retry_permitted": False,
        "authorizes_action": False,
        "full_cost_micro_usd": None,
    }


class QueryReceipts:
    def __init__(self, connection: PgConnection) -> None:
        self.connection = connection

    def replay(self, session: str, task: str, request: str, digest: str) -> dict[str, Any] | None:
        """Read the receipt and active session/task in the same read snapshot."""
        row = self.connection.execute(
            "SELECT r.request_digest, r.response, t.body FROM query_requests_v2 AS r "
            "JOIN sessions AS s ON s.id=r.session_id AND s.state!='OFF' "
            "JOIN query_tasks_v2 AS t ON t.session_id=r.session_id AND t.task_key=r.task_key "
            "WHERE r.session_id=? AND r.task_key=? AND r.request_id=?",
            (session, task, request),
        ).fetchone()
        if row is None or json.loads(row[2])["state"] != "running":
            return None
        if row[0] != digest:
            raise ValueError("query_idempotency_conflict")
        return json.loads(row[1])

    def status(self, session_id: str, task_key: str, request_id: str | None) -> list[dict[str, Any]]:
        """Combine reservations and stored responses into status receipts for this task or request."""
        suffix = " AND request_id=?" if request_id is not None else ""
        params = (session_id, task_key, request_id) if request_id is not None else (session_id, task_key)
        operations = {
            r["request_id"]: r for r in self.connection.execute("SELECT * FROM query_operations_v2 WHERE session_id=? AND task_key=?" + suffix, params)
        }
        responses = {
            r["request_id"]: {**json.loads(r["response"]), "request_digest": r["request_digest"]}
            for r in self.connection.execute(
                "SELECT request_id,request_digest,response FROM query_requests_v2 WHERE session_id=? AND task_key=?" + suffix, params
            )
        }
        if request_id is not None and request_id not in operations and request_id not in responses:
            raise ValueError("query_operation_not_found")
        rows = [_operation_view(operations.get(rid), responses.get(rid)) for rid in sorted(set(operations) | set(responses))]
        return rows

    def save(self, session: str, task: str, request: str, digest: str, query: str, response: str) -> None:
        """Store the original bytes with the query; the service commits the whole operation."""
        if not self.connection.in_transaction:
            raise RuntimeError("query_receipt_requires_transaction")
        self.connection.execute(
            "INSERT INTO query_requests_v2(session_id,task_key,request_id,request_digest,query_id,response) VALUES(?,?,?,?,?,?)",
            (session, task, request, digest, query, response),
        )

    def response(self, session: str, task: str, query: str) -> dict[str, Any]:
        """Read a bound historical response. Delivery rechecks freshness separately."""
        row = self.connection.execute(
            "SELECT response FROM query_requests_v2 WHERE session_id=? AND task_key=? AND query_id=?", (session, task, query)
        ).fetchone()
        if row is None:
            raise PermissionError("query_task_binding_mismatch")
        return json.loads(row[0])
