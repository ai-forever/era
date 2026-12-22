"""Owner disposition for an expired desktop task whose worker did not report."""

from era.hosts.standalone_session import StandaloneSession
import json
from pathlib import Path
import time

from era.storage import database as db
from era.foundation.runtime_io import digest
from era.hosts.host_signing import owner_key_matches


def _require(condition: object, code: str = "expired_task_evidence_incomplete") -> None:
    if not condition:
        raise ValueError(code)


def recover(owner: StandaloneSession, session_id: str, task_key: str, owner_key_file: str | Path) -> dict:
    # StandaloneSession exclusively owns this installation for the entire command.
    """Authorize the owner, recover the expired task and return its release receipt."""
    _require(owner_key_matches(owner.host_key_path, owner_key_file), "owner_credential_invalid")
    binding = owner.binding or {}
    service = owner.service
    historic = service.session_binding(session_id, active=False)
    _require(historic.get("client") == "codex-desktop-skill", "expired_task_binding_mismatch")
    service.verify_journal()
    journal = service.db
    target = (session_id, task_key)
    row = journal.execute("SELECT deadline FROM standalone_task_limits WHERE session_id=? AND task_key=?", target).fetchone()
    if not row or row[0] > time.time():
        raise ValueError("task_deadline_not_elapsed")
    task = service.session_task(*target, active=False)
    _require(not task.get("report") and not task.get("publication"))
    _require(bool(task.get("slice")) == bool(task.get("borrow_id")))
    task.setdefault("borrow_id", None)
    proof = {
        "session_id": session_id,
        "task_key": task_key,
        "task_id": task["task_id"],
        "borrow_id": task["borrow_id"],
        "deadline_unix": row[0],
        "task_outcome": None,
    }
    scope = digest([service.namespace, session_id, task_key])
    event_id = "desktop-expired:" + scope
    earlier = journal.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone()
    if earlier:
        _require(task["state"] == "interrupted")
        receipt = service.record_expired_task(event_id, *target, proof, replay=True)
        return {"status": "expired_task_released", "receipt": receipt}
    _require(binding.get("client") == "codex-desktop-skill" and binding.get("session_id") == session_id, "expired_task_binding_mismatch")
    _require(not journal.execute("SELECT 1 FROM blocking_stages LIMIT 1").fetchone(), "expired_task_has_unresolved_operations")
    pending = journal.execute("SELECT session_id,task_key FROM tasks WHERE state IN ('running','recovery_required')").fetchall()
    _require(len(pending) == 1 and tuple(pending[0]) == target)
    # Commit the closure and its recovery marker together. A crash after this
    # commit can only finish the same journal transition on an explicit retry.
    with db.atomic() as core:
        marker = core.execute("SELECT detail FROM events WHERE kind='desktop.borrow_expired' AND ref=?", (event_id,)).fetchall()
        borrow = core.execute(
            "SELECT * FROM borrows WHERE id=? AND task_id=? AND agent_id=?", (task["borrow_id"], task["task_id"], task["agent_id"])
        ).fetchone()
        if task["borrow_id"]:
            _require(borrow and borrow["outcome"] is None and json.loads(borrow["applied_ids"]) == [])
        else:
            _require(not core.execute("SELECT 1 FROM borrows WHERE task_id=?", (task["task_id"],)).fetchone())
        if marker:
            _require(len(marker) == 1 and json.loads(marker[0][0]) == proof and (not borrow or borrow["closed_at"] is not None))
        else:
            _require(task["state"] == "running" and (not borrow or borrow["closed_at"] is None or borrow["expires_at"] <= time.time()))
        pending_work = core.execute(
            """
            SELECT EXISTS (SELECT 1 FROM operations WHERE state IN ('pending','unknown'))
                OR EXISTS (SELECT 1 FROM llm_attempts WHERE finished_at IS NULL)
                OR EXISTS (SELECT 1 FROM llm_attempts WHERE
                    (task_id=? OR operation_id IN (?,?,?)) AND (status!='completed' OR net_loss!=0))
                OR EXISTS (SELECT 1 FROM application_reports WHERE borrow_id=?)
                OR EXISTS (SELECT 1 FROM artifacts WHERE source_task_id=?)
            """,
            (
                task["task_id"],
                "autonomy-begin:" + scope,
                "autonomy-address:" + task["task_id"],
                "autonomy-publish:" + scope,
                task["borrow_id"],
                task["task_id"],
            ),
        ).fetchone()
        _require(pending_work is not None and not pending_work[0], "expired_task_has_unresolved_operations")
        if not marker:
            now = time.time()
            from .owner_lifecycle import release_neutral

            release_neutral(task, "desktop_expired")
            core.execute("INSERT INTO events(at,kind,ref,detail) VALUES (?,'desktop.borrow_expired',?,?)", (now, event_id, json.dumps(proof, sort_keys=True)))
    receipt = service.record_expired_task(event_id, *target, proof)
    return {"status": "expired_task_released", "receipt": receipt}
