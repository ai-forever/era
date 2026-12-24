"""Lifecycle and audit for FA-only local hosts. No loans, grades or verification."""

from __future__ import annotations

from .report_receipts import EventRef
from typing import cast, Protocol, Iterator
from ..storage.standalone_session_records import SessionRecords
from ..storage.pg import Row
from .memory_context import _MemoryOwner
import json
import time

from ..foundation.autonomy_journal import digest
from .host_signing import receipt_signature, verify_host_event


from .direct_memory import DirectMemory


def _backend(owner: _LocalOwner) -> DirectMemory:
    direct = owner.direct
    if direct is None:
        raise RuntimeError("direct_memory_required")
    return direct


class _LocalOwner(_MemoryOwner, Protocol):
    @property
    def direct(self) -> DirectMemory | None: ...


def local(owner: _LocalOwner) -> bool:
    """Check whether the local host handles this FA-only task."""
    return owner.memory_mode in ("solo", "anarchy") and (owner.binding or {}).get("client") != "network"


def active_tasks(owner: _LocalOwner, sid: str, *, include_expired: bool = False) -> list[dict]:
    """List local FA tasks for the session, optionally including expired tasks."""
    rows = owner.service.db.execute(
        "SELECT t.task_key,l.deadline FROM fa_tasks t JOIN standalone_task_limits l "
        "ON l.session_id=t.sid AND l.task_key=t.task_key "
        "WHERE t.lane=? AND t.sid=? AND t.state='running' ORDER BY t.task_key",
        (_backend(owner).lane, sid),
    ).fetchall()
    now = time.time()
    return [{"task_key": key, "state": "running" if deadline > now else "expired"} for key, deadline in rows if include_expired or deadline > now]


def _running(owner: _LocalOwner, sid: str, key: str) -> None:
    if owner._sid() != sid or not local(owner):
        raise PermissionError("host_session_binding_mismatch")
    owner.service.session_binding(sid, active=True)
    if _backend(owner)._task(key)[4] != "running":
        raise ValueError("standalone_task_not_running")


def delivery(owner: _LocalOwner, sid: str, key: str, visible: dict, *, level: str) -> dict:
    """A prepared slice or host hand-off is never proof of use."""
    if level not in {"prepared", "host_context_accepted"}:
        raise ValueError("invalid_delivery_level")
    with owner._lock, owner._work(key):
        _running(owner, sid, key)
        if visible.get("agent_id") != _backend(owner)._task(key)[2] or visible.get("memory_mode") != owner.memory_mode:
            raise ValueError("prepared_payload_not_bound_to_memory_slice")
        payload = {
            "level": level,
            "payload_sha256": digest(visible),
            "memory_mode": owner.memory_mode,
            "claim_only": level == "host_context_accepted",
            "materials": [{k: card[k] for k in ("id", "version", "content_sha256") if k in card} for card in visible.get("advisories", [])],
        }
        eid = "fa-delivery:" + digest([sid, key, payload])
        return owner.service._event(eid, sid, key, "delivery", payload)


def observation(owner: _LocalOwner, sid: str, key: str, signed: dict) -> dict:
    """Store authenticated evidence locally. Never treat it as a verified fact."""
    body = verify_host_event(owner.host_key_path.parent, signed)
    if body.get("session_id") != sid or body.get("task_key") != key or body.get("namespace") != owner.config["namespace"]:
        raise PermissionError("host_observation_identity_mismatch")
    event = body.get("observation")
    eid = body.get("event_id")
    if not isinstance(eid, str) or not eid.strip() or not isinstance(event, dict) or event.get("event") not in {"tool_result", "observation_source"}:
        raise ValueError("invalid_host_observation")
    _running(owner, sid, key)
    receipt = owner.service._event(eid, sid, key, "host_observation", event)
    return {**receipt, "receipt_signature": receipt_signature(owner.host_key_path, body, receipt)}


def follow_up(owner: _LocalOwner, sid: str, key: str, eid: str, query: str, signed: dict | None) -> dict:
    """Check the host capture before issuing a follow-up lookup."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("follow_up_query_required")
    _running(owner, sid, key)
    if signed is not None:
        observation(owner, sid, key, signed)
    if (
        not isinstance(eid, str)
        or not owner.service.db.execute(
            "SELECT 1 FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='host_observation'",
            (eid, sid, key),
        ).fetchone()
    ):
        raise ValueError("follow_up_requires_captured_tool_result")
    # Only the host's new question reaches FA. Original command output stays local.
    return _backend(owner).query(key, 6000, query)


def dispatch_records(owner: _LocalOwner, sid: str, key: str, records: SessionRecords) -> Iterator[Row]:
    """Yield recorded model calls for the task in event order."""
    _backend(owner)._task(key)
    events = owner.service.db.execute("SELECT body FROM events WHERE session_id=? AND task_key=? AND kind='fa_dispatch' ORDER BY seq", (sid, key)).fetchall()
    for (body,) in events:
        operation = json.loads(body)["operation"]
        # The existing ledger reader accepts begin, address and publish operation IDs.
        yield from records.completed_model_dispatches(operation, operation, operation)


def interrupt(owner: _LocalOwner, sid: str, key: str, reason: str) -> dict:
    """Caller owns the journal transaction and signals any in-flight call first."""
    if owner._sid() != sid:
        raise PermissionError("host_session_binding_mismatch")
    state = _backend(owner)._task(key)[4]
    if state not in {"running", "interrupted"}:
        raise ValueError("standalone_task_not_running")
    db = owner.service.db
    db.execute("INSERT OR IGNORE INTO standalone_task_interrupts VALUES(?,?,?,?)", (sid, key, reason, time.time()))
    saved = db.execute("SELECT reason FROM standalone_task_interrupts WHERE session_id=? AND task_key=?", (sid, key)).fetchone()
    if not saved:
        raise RuntimeError("missing_interrupt_record")
    original = saved[0]
    db.execute(
        "UPDATE fa_tasks SET state='interrupted' WHERE lane=? AND sid=? AND task_key=? AND state='running'",
        (_backend(owner).lane, sid, key),
    )
    receipt = owner.service._event(
        "standalone-interrupt:" + digest([sid, key]),
        sid,
        key,
        "host_observation",
        {"event": "interrupted", "reason": original},
    )
    return {**receipt, "task_state": "interrupted", "task_success": None}


def report(owner: _LocalOwner, sid: str, key: str, event_id: str | None, payload: dict, publish: bool | None) -> dict:
    """Commit a local report receipt atomically with the FA mode's decision."""
    from .report_receipts import report_receipt

    for field in ("outcome", "journal", "result"):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            raise ValueError("report_text_required")
    if payload["outcome"] not in {"success", "failure", "unknown", "interrupted"}:
        raise ValueError("invalid_task_outcome")
    if payload.get("application_reports") is not None and not isinstance(payload["application_reports"], list):
        raise ValueError("invalid_application_reports")
    if (owner.binding or {}).get("client") == "codex-desktop-skill" and publish is not False:
        raise PermissionError("desktop_report_only")
    owner.service.session_binding(sid, active=True)
    eid = event_id or "standalone-result:" + digest([sid, key])
    with owner.service.journal.transaction():
        requested = publish is not False
        result = _backend(owner).report(key, digest([sid, key, eid]), payload)
        if result.get("state") != "completed":
            return result
        record = owner.service._event(
            eid,
            sid,
            key,
            "fa_task_result",
            {
                "outcome": payload["outcome"],
                "journal": payload["journal"],
                "result": payload["result"],
                "experience_sha256": digest({k: v for k, v in payload.items() if k not in ("clarification_id", "clarification_answer")}),
                "publication_requested": requested,
                "outcome_verification": "unverified_claim",
                "memory_mode": owner.memory_mode,
            },
        )
        publication = result if requested else "not_requested"
        receipt = dict(report_receipt(cast(EventRef, record), {} if requested else "not_requested", requested=requested, outcome=payload["outcome"]))
        receipt["application_verification"] = result["application_verification"]
        if requested:
            rows = result["fa_decisions"]
            decisions = {row["decision"] for row in rows}
            reasons = {row["reason"] for row in rows}
            receipt.update(result)
            receipt["accepted_versions"] = result["admitted"]
            if rows:
                receipt["decision"] = next(iter(decisions)) if len(decisions) == 1 else "mixed"
                receipt["reason"] = next(iter(reasons)) if len(reasons) == 1 else "see_candidates"
    return dict(state="completed", task_result=record, publication=publication, publication_receipt=receipt)
