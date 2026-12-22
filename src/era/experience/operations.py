"""Durable receipts for synchronous submit/execute/report/generation; not a job queue.

An interrupted execution is UNKNOWN, never silently executed again. Report
stages can resume because each checkpoint and its effects share a transaction.
"""

from __future__ import annotations

from ..storage.pg import Row


import hashlib
import json

from ..foundation.redaction import safe as safe
from ..foundation.failure_codes import error_detail
from ..storage import database as db


def dumps(value: dict | list | tuple | str | int | float | bool | None) -> str:
    """Serialize the safe representation used in persistent operation records."""
    return json.dumps(safe(value), ensure_ascii=False, sort_keys=True)


def _row(operation_id: str) -> Row | None:
    return db.operation_records().operation(operation_id)


def _publication_held(operation_id: str) -> bool:
    return db.operation_records().publication_held(operation_id, operation_id) is not None


def inspect(operation_id: str) -> dict:
    """Read the recorded operation state, recovery information and known usage."""
    with db.WRITE_LOCK:
        r = _row(operation_id)
        if not r:
            if _publication_held(operation_id):
                return {
                    "operation_id": operation_id,
                    "kind": "report",
                    "state": "unknown",
                    "disposition": "held",
                    "publication": "unknown",
                    "retryable": False,
                    "error": {"type": "publication_held", "retryable": False},
                }
            return {"error": "operation_not_found", "operation_id": operation_id}
        # Recovery is an explicit begin transition, never a side effect of polling.
        error = json.loads(r["error"])
        if r["state"] == "failed" and r["kind"] != "report":
            error["retryable"] = False
        disposition = {}
        if r["kind"] == "report" and _publication_held(operation_id):
            error["retryable"] = False
            disposition = {"disposition": "held", "publication": "unknown", "retryable": False}
        return {
            **disposition,
            "operation_id": r["id"],
            "kind": r["kind"],
            "state": r["state"],
            "stage": r["stage"],
            "updated_at": r["updated_at"],
            "result": json.loads(r["result"]),
            "error": error,
            "partial_result": {
                k: v
                for k, v in json.loads(r["data"]).items()
                if k
                in (
                    "trace",
                    "output_manifest",
                    "usage",
                    "candidate_id",
                    "previous_agent_id",
                    "exam_context",
                    "mutation_status",
                    "previous_harness_id",
                    "source_artifact_id",
                    "completed_groups",
                    "candidate_sources",
                )
            },
        }


def begin(kind: str, logical_key: str, payload: dict, operation_id: str = "", *, competing_proposal: bool = False) -> tuple[str, bool, dict | None]:
    """Return (canonical id, admitted, replay/status). Hashes bind retries."""
    requested = operation_id or logical_key
    raw = dumps(payload)
    # New submit keys bind exact input, even when sensitive values are
    # redacted in the stored payload. Keep existing execute/report hashes
    # compatible with their receipts; no historical operation is migrated.
    hash_input = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if kind in ("submit", "next_generation", "evolve_harness", "propose_version", "condense")
        else raw
    )
    digest = hashlib.sha256(hash_input.encode()).hexdigest()
    with db.atomic():
        store = db.operation_records()
        held = store.held_submission(requested, logical_key)
        if held:
            return held[0], False, {"error": "publication_held", "operation_id": held[0], "operation_state": "unknown", "retryable": False}
        r = store.original(requested, logical_key)
        if not r and competing_proposal:
            raise RuntimeError("pending_proposal_receipt_missing")
        if r is None:
            if store.insert(requested, kind, logical_key, digest, raw, store.owner(), db.now(), db.now()):
                return requested, True, None
            # At READ COMMITTED the next statement sees the winning transaction.
            r = store.original(requested, logical_key)
            if r is None:
                raise RuntimeError("concurrent_operation_receipt_missing")
        if r["kind"] != kind or r["logical_key"] != logical_key or r["payload_hash"] != digest:
            return requested, False, {"error": "operation_payload_conflict", "operation_id": requested, "operation_state": "failed"}
        oid = r["id"]
        if kind == "report" and _publication_held(oid):
            return oid, False, {"error": "publication_held", "operation_id": oid, "operation_state": "unknown", "retryable": False}
        if r["state"] == "completed":
            result = json.loads(r["result"])
            if kind == "report":
                result["already_reported"] = True
            return oid, False, result
        if r["state"] == "pending" and (competing_proposal or store.owner_active(r["owner"])):
            return oid, False, {"operation_id": oid, "operation_state": "pending", "already_reported": kind == "report"}
        # Only a report resumes by stages. Submit/execute stay fail-closed.
        if kind != "report":
            if r["state"] == "pending":
                store.take_ownership(store.owner(), oid)
                fail(oid, "unknown", "process_interrupted")
            status = inspect(oid)
            return oid, False, {"operation_id": oid, "operation_state": status["state"], "error": status["error"]}
        store.resume_report(store.owner(), db.now(), oid)
        return oid, True, None


def data(operation_id: str) -> dict:
    """Read persisted stage data or return an empty object when the operation is absent."""
    r = _row(operation_id)
    return json.loads(r["data"]) if r else {}


def checkpoint(operation_id: str, stage: str, updates: dict | None = None) -> None:
    """Persist the operation stage and its accumulated progress fields."""
    with db.atomic():
        row = _require_owner(operation_id)
        merged = {**json.loads(row["data"]), **(updates or {})}
        store = db.operation_records()
        written = store.save_checkpoint(stage, dumps(merged), db.now(), operation_id, store.owner())
        if not written:
            raise RuntimeError("operation_already_terminal")


def complete(operation_id: str, result: dict) -> dict:
    """Persist the completed operation and return its result."""
    with db.atomic():
        existing = _require_owner(operation_id)
        result = safe({**result, "operation_id": operation_id, "operation_state": "completed"})
        store = db.operation_records()
        if existing["state"] == "completed" and json.loads(existing["result"]) == result:
            return result
        if existing["state"] != "pending":
            raise RuntimeError("operation_already_terminal")
        written = store.complete(dumps(result), db.now(), operation_id, store.owner())
        if not written:
            previous = _row(operation_id)
            if previous is None or previous["state"] != "completed" or json.loads(previous["result"]) != result:
                raise RuntimeError("operation_already_terminal")
        return result


def fail(operation_id: str, state: str, error_type: str, detail: str = "") -> dict:
    """Persist the failure state and expose the recovery disposition in the receipt.

    `detail` is a short diagnostic from `error_detail`. It never carries request content.
    """
    with db.atomic():
        row = _require_owner(operation_id)
        if row["state"] != "pending":
            raise RuntimeError("operation_already_terminal")
        error = {
            "error_type": error_type,
            "retryable": state == "failed" and row["kind"] == "report",
            "message": "Operation interrupted; inspect durable state before retry.",
        }
        if detail:
            error["detail"] = detail
        store = db.operation_records()
        written = store.fail(state, dumps(error), db.now(), operation_id, store.owner())
        if not written:
            raise RuntimeError("operation_already_terminal")
        return {"operation_id": operation_id, "operation_state": state, "error": error}


def abort_uncommitted(operation_id: str, error: Exception, *, mutation: bool = False) -> dict:
    """Roll back partial effects before recording an interrupted operation."""
    with db.WRITE_LOCK:
        db.operation_records().rollback_uncommitted()
    details: dict[str, object] = {"usage": usage(operation_id)}
    if mutation:
        details["mutation_status"] = "unknown"
    checkpoint(operation_id, "interrupted", details)
    return fail(operation_id, "unknown", getattr(error, "error_type", type(error).__name__), error_detail(error))


def _require_owner(operation_id: str) -> Row:
    row = _row(operation_id)
    if not row or row["owner"] != db.operation_records().owner():
        raise RuntimeError("operation_owner_fence_mismatch")
    if row["kind"] == "report" and _publication_held(operation_id):
        raise RuntimeError("publication_held")
    return row


def held_out() -> bool:
    """Frozen profiles are immutable for maintenance, including manual calls."""
    return db.operation_records().is_frozen()


def usage(operation_id: str, snapshot: dict | None = None) -> dict:
    """Include earlier failed attempts when a durable report is resumed."""
    from . import metrics

    out = {**(snapshot or {}), **metrics.llm_usage(operation_id=operation_id)}
    out["llm_calls"] = out["calls"]
    return out
