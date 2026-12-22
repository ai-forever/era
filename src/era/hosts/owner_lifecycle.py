"""Reconcile local task disposition with its own immutable core binding."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autonomy import AutonomyService
    from ..storage.pg import Row

from ..foundation.autonomy_journal import canonical, cleaned, digest
from ..storage import database as db


class ExpiredDelivery(ValueError):
    """The original receipt is historical. It grants no further delivery."""

    def __init__(self, borrow_id: str) -> None:
        super().__init__("borrow_no_longer_valid")
        self.receipt = {
            "borrow_id": borrow_id,
            "historical": True,
            "artifacts": [],
            "availability": {"status": "unavailable", "reason": "borrow_no_longer_valid", "automatic_retry": False},
        }


def lease_active(task: dict) -> bool:
    """An old delivery remains an audit record, never a new right to act."""
    bid = task.get("borrow_id")
    if not bid:
        return False
    row = db.borrow_records().borrow(bid)
    if not row or (row["task_id"], row["agent_id"]) != (task["task_id"], task["agent_id"]):
        raise ValueError("borrow_task_binding_mismatch")
    return row["closed_at"] is None and row["expires_at"] > time.time()


def release_neutral(task: dict, reason: str) -> None:
    """End a local task without counting interruption as failed practice.

    The journal may be reopened after the core commit. The same transition is
    then a no-op. Never touch another task or an already adjudicated outcome.
    """
    tid, aid, bid = task.get("task_id"), task.get("agent_id"), task.get("borrow_id")
    if not tid or not aid or task.get("publication") or task.get("envelope", {}).get("task_id"):
        return
    with db.atomic() as c:
        row = c.execute("SELECT status FROM tasks WHERE id=? AND agent_id=? FOR UPDATE", (tid, aid)).fetchone()
        if not row:
            raise ValueError("task_binding_mismatch")
        if row["status"] == "закрыта":
            return
        if row["status"] != "в работе":
            raise ValueError("task_requires_owner_review")
        if c.execute("SELECT 1 FROM operations WHERE logical_key=?", ("report:" + tid,)).fetchone():
            raise ValueError("publication_already_started")
        if bid:
            bound = c.execute("SELECT outcome, applied_ids FROM borrows WHERE id=? AND task_id=? AND agent_id=? FOR UPDATE", (bid, tid, aid)).fetchone()
            if not bound or bound["outcome"] is not None or json.loads(bound["applied_ids"]):
                raise ValueError("borrow_requires_owner_review")
            c.execute("UPDATE borrows SET closed_at=COALESCE(closed_at,?),learning_allowed=0 WHERE id=?", (db.now(), bid))
        if c.execute("SELECT 1 FROM borrows WHERE task_id=? AND closed_at IS NULL", (tid,)).fetchone():
            raise ValueError("unresolved_task_borrow")
        c.execute("UPDATE tasks SET status='закрыта',learning_allowed=0 WHERE id=? AND agent_id=?", (tid, aid))
        db.log("task.closed_without_assessment", tid, {"borrow_id": bid, "reason": reason})


def reconcile_publication(service: AutonomyService, sid: str, key: str) -> dict | None:
    """Repair a lost journal commit only from a matching completed core operation."""
    oid = "autonomy-publish:" + digest([service.namespace, sid, key])
    task = service.session_task(sid, key, active=False)
    report = task.get("report")
    if not report or task["state"] not in {"experience_staged", "published"}:
        return None
    stage = service.db.execute("SELECT * FROM stages WHERE id=?", (oid,)).fetchone()
    if not stage or stage["payload_hash"] != digest(cleaned(report)) or stage["state"] not in {"complete", "unknown"}:
        return None
    op = db.operation_records().operation(oid)
    result = checked_publication(task, report, stage, op)
    if result is None:
        return None
    with service.journal.transaction():
        service.db.execute("UPDATE stages SET state='complete',result=?,error='' WHERE id=? AND state='unknown'", (canonical(result), oid))
        service.journal.commit_publication(sid, key, oid, result, append=service._event)
    return result


def checked_publication(task: dict, report: dict, stage: Row | dict, op: Row | dict | None) -> dict | None:
    """Verify publication evidence for both serial recovery and read-only receipt replay."""
    if not op or op["kind"] != "report" or op["state"] != "completed" or op["logical_key"] != "report:" + task["task_id"]:
        return None
    payload = json.loads(op["payload"])
    from ..experience import operations
    from hashlib import sha256

    if (
        sha256(op["payload"].encode()).hexdigest() != op["payload_hash"]
        or payload.get("task_id") != task["task_id"]
        or payload.get("agent_id") != task["agent_id"]
        or payload.get("beacon_delivery", {}).get("borrow_id") != task["borrow_id"]
        or payload.get("journal") != operations.safe(report["journal"])
        or payload.get("result") != operations.safe(report["result"])
        or payload.get("new_experiences") != operations.safe(report["experience_candidates"])
    ):
        raise ValueError("publication_recovery_binding_mismatch")
    result = cleaned(json.loads(op["result"]))
    if not result or result.get("error") or (stage["state"] == "complete" and json.loads(stage["result"]) != result):
        raise ValueError("publication_recovery_result_mismatch")
    if task.get("publication") is not None and task["publication"] != result:
        raise ValueError("publication_recovery_conflict")
    return result
