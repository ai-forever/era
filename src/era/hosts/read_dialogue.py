"""Task-bound Bastion read interviews. No new query, publication or permission is created."""

from __future__ import annotations


from .memory_context import _MemoryOwner
from ..core.decision_policy import answer_kind
from ..core.read_arbitration import arbitration_context
from ..foundation import operation_metrics
from ..foundation.autonomy_journal import cleaned, digest
from .experience_dialogue import _events
from .network_errors import RequestError
from .owner_lifecycle import lease_active

LIMIT = 2
_KIND = "fa_read_review"


def _scope() -> str:
    from ..experience.work_order import _ORDER

    bound = _ORDER.get()
    return digest([bound[0].proposal(), bound[1]] if bound else None)


def _records(owner: _MemoryOwner, key: str) -> list[dict]:
    rows = _events(owner, key, _KIND)
    if rows and rows[-1]["scope"] != _scope():
        raise RequestError(409, "clarification_contract_changed")
    return rows


def lookup(owner: _MemoryOwner, key: str, cid: str) -> dict:
    """Recover the original lookup for a recorded clarification."""
    for row in _records(owner, key):
        if row.get("cid") == cid:
            return row["lookup"]
    raise RequestError(409, "unknown_clarification")


def _normalize(value: str) -> str:
    return " ".join(value.casefold().split()).strip(" .?!。！？")


def _alive(owner: _MemoryOwner, sid: str, key: str) -> dict:
    current = owner.service.session_task(sid, key)
    if not owner._is_active():
        owner.interrupt_task(key, "deadline_or_cancel_before_delivery")
        raise RuntimeError("standalone_task_cancelled_or_expired")
    if current["state"] not in {"running", "recovery_required"} or not lease_active(current):
        raise RequestError(409, "clarification_inactive")
    return current


def _reply(owner: _MemoryOwner, sid: str, key: str, selected: dict, row: dict | None) -> dict:
    task = _alive(owner, sid, key)
    if row and row["decision"] in {"clarify", "reject", "decline"}:
        result: dict = dict(phase="read", memory_mode="bastion", artifacts=[], advisories=[], ready_to_execute=False, automatic_retry=False)
        if row["decision"] == "clarify":
            cid, question = row["cid"], row["question"]
            return dict(
                result,
                state="clarification_required",
                clarification_id=cid,
                round=len(row["history"]) + 1,
                max_rounds=LIMIT,
                questions=[dict(item=0, field="context", reason="insufficient", question=question)],
                next=dict(action="answer_clarification", clarification_id=cid, prompt=question),
            )
        return dict(result, state="declined" if row["decision"] == "reject" else "cancelled", delivery_decision="no", fa_read=row["decision"])
    with operation_metrics.stage("owner_delivery") as metrics:
        result = owner._deliver(key, selected)
        metrics["rows"] = len(result.get("artifacts") or ())
        from .shared_graph import pending

        candidates = pending(owner, task["envelope"].get("class_hint", ""), task["envelope"]["text"])
        if candidates:
            result = dict(result, review_candidates=candidates)
        if row:
            result = dict(result, fa_read=row["decision"])
        return result


def _record(
    owner: _MemoryOwner,
    sid: str,
    key: str,
    lookup: dict,
    selected: dict,
    events: list[dict],
    history: list[dict] | None = None,
    previous: dict | None = None,
    answer_hash: str | None = None,
) -> dict:
    if not events and not previous:
        return _reply(owner, sid, key, selected, None)
    history = history or []
    verdict = events[-1] if events else {}
    decision = verdict.get("decision", "unavailable" if selected.get("availability") else "agreement")
    row = dict(history=history, decision=decision, lookup=lookup, scope=_scope(), events=events)
    if previous:
        row.update(parent=previous["cid"], answer_hash=answer_hash)
    if decision == "clarify":
        q = cleaned(verdict["question"]).strip()
        failure = selected.get("availability") or {}
        if (
            len(history) >= LIMIT
            or not q
            or any(r["final"] or _normalize(q) == _normalize(r["question"]) for r in history)
            or failure.get("stage") != "situation_encoding"
            or failure.get("reason") != "protocol_failure"
        ):
            row["decision"] = "reject"
        else:
            row.update(cid="fa-read-" + digest([sid, key, row, q]), question=q)
    owner.service._event("fa-read-review:" + digest([sid, key, row.get("parent")]), sid, key, _KIND, row)
    return _reply(owner, sid, key, selected, row)


def start(owner: _MemoryOwner, sid: str, key: str, budget: int, query: str | None) -> dict:
    """Start a Bastion read or replay the last durable decision."""
    records = _records(owner, key)
    if records:
        return _replay(owner, sid, key, records[-1])
    with arbitration_context() as events:
        selected = owner.service.get_slice(sid, key, budget=budget, query=query)
    return _record(owner, sid, key, dict(budget=budget, query=query), selected, events)


def _replay(owner: _MemoryOwner, sid: str, key: str, row: dict) -> dict:
    # Revalidate a released slice against current leases, facts, versions and revocations.
    selected: dict = {}
    if row["decision"] not in ("clarify", "reject", "decline"):
        selected = owner.service.get_slice(sid, key, **row["lookup"])
    return _reply(owner, sid, key, selected, row)


def retry(owner: _MemoryOwner, sid: str, key: str, recovery_id: str) -> dict:
    # A transport recovery must never reset a worker interview or a settled refusal.
    """Retry a failed encoding or replay an existing decision."""
    records = _records(owner, key)
    if records:
        return _replay(owner, sid, key, records[-1])
    task = owner.service.session_task(sid, key)
    with arbitration_context() as events:
        selected = owner.service.retry_encoding(sid, key, recovery_id, limit=owner.config.get("max_encoding_recoveries", 1))
    if events:
        return _record(owner, sid, key, task["slice_request"], selected, events)
    return owner._deliver(key, selected)


def resume(owner: _MemoryOwner, sid: str, key: str, cid: str, answer: str | None = None, kind: str | None = None) -> dict:
    """Continue the recorded read after validating the answer and task state."""
    if not isinstance(cid, str) or not cid.startswith("fa-read-"):
        raise RequestError(409, "unknown_clarification")
    if answer is None and kind in ("unknown", "decline"):
        answer = kind
    if not isinstance(answer, str) or len(answer) > 4000:
        raise RequestError(400, "invalid_clarification_answer")
    answer = cleaned(answer).strip() or "unknown"
    actual = answer_kind(answer)
    if kind is not None and kind != actual:
        raise RequestError(400, "inconsistent_answer_kind")
    records = _records(owner, key)
    signature = digest([actual, answer])
    for prior in records:
        if prior.get("parent") == cid:
            if signature != prior["answer_hash"]:
                raise RequestError(409, "clarification_answer_changed")
            return _replay(owner, sid, key, records[-1])
    if not records or records[-1].get("cid") != cid:
        raise RequestError(409, "unknown_clarification")
    last = records[-1]
    task = _alive(owner, sid, key)
    if task.get("pending_observation") or task.get("slice_request") != last["lookup"]:
        raise RequestError(409, "clarification_context_changed")
    history = last["history"]
    repeated = any(_normalize(answer) == _normalize(item["answer"]) for item in history)
    final = actual != "content" or repeated or len(history) + 1 >= LIMIT
    history = [*history, dict(question=last["question"], answer=answer, final=final)]
    # Persist the exact answer before the model call. An uncertain reply can only be
    # reconciled for the identical operation, never with a different worker answer.
    owner.service._event("fa-read-answer:" + digest([sid, key, cid]), sid, key, "fa_read_answer", dict(cid=cid, answer_sha256=signature, final=final))
    if actual == "decline":
        return _record(owner, sid, key, last["lookup"], {}, [dict(decision="decline")], history, last, signature)
    with arbitration_context(answers=history) as events:
        # Worker replies have their own bounded allowance, independent of transport retries.
        selected = owner.service.retry_encoding(sid, key, cid, limit=owner.config.get("max_encoding_recoveries", 1) + LIMIT)
    return _record(owner, sid, key, last["lookup"], selected, events, history, last, signature)
