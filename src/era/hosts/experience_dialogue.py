"""Durable FA interview. No pending turn reserves a publication or closes a borrow."""

from __future__ import annotations

import json
from contextlib import AbstractContextManager
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from ..core import decision_policy, worker_report
from ..experience import experience_intake, worker_context, catalog_experience, host_steps
from ..foundation.autonomy_journal import cleaned, digest
from ..models import llm
from .report_receipts import PendingReport
from .owner_lifecycle import ExpiredDelivery, lease_active

if TYPE_CHECKING:
    from .autonomy import AutonomyService


class _IntakeOwner(Protocol):
    @property
    def service(self) -> AutonomyService: ...

    @property
    def binding(self) -> dict | None: ...

    @property
    def config(self) -> dict: ...

    def _sid(self) -> str: ...

    def _is_active(self) -> bool: ...

    def _intake_session(self, oid: str) -> AbstractContextManager[dict]: ...


def _events(owner: _IntakeOwner, key: str, kind: str) -> list[dict]:
    rows = owner.service.db.execute(
        "SELECT body,digest FROM events WHERE session_id=? AND task_key=? AND kind=? ORDER BY seq", (owner._sid(), key, kind)
    ).fetchall()
    result = []
    for row in rows:
        body = json.loads(row[0])
        if digest(body) != row[1]:
            raise ValueError("experience_history_mismatch")
        result.append(body)
    return result


def _run(owner: _IntakeOwner, task: dict, oid: str, payload: dict, *, initial: bool) -> dict:
    with (
        owner._intake_session(oid) as session,
        worker_context.task_scope(session, task),
        llm.call_scope(task_id=task["task_id"], borrow_id=task.get("borrow_id") or "", operation_id=oid, phase="experience_intake"),
    ):
        if initial:
            return experience_intake.request(task)
        return experience_intake.review(task, **payload)


def opening(owner: _IntakeOwner, key: str, task: dict, binding: str, collect: bool) -> dict:
    """Reuse the original experience request or ask FA to prepare one for this task."""
    saved = _events(owner, key, "experience_request")
    if saved:
        return saved[0]
    if not collect or task.get("report"):
        return worker_report.request(binding)
    oid = "fa-request:" + binding
    result = owner.service._stage(oid, {"context": binding, "input": task["envelope"]}, lambda: _run(owner, task, oid, {}, initial=True))
    if not owner._is_active() or result.get("context_id") != binding:
        raise ValueError("experience_request_inactive")
    owner.service._event(oid, owner._sid(), key, "experience_request", result)
    return result


def _envelope(positive_experience: dict, clarification_id: str | None) -> dict:
    if "clarification_id" in positive_experience:
        # Some agents echo the transport field inside the proposal. Accept exact
        # duplication only, never infer the transport binding from worker content.
        positive_experience = dict(positive_experience)
        if not isinstance(clarification_id, str) or not clarification_id or positive_experience.pop("clarification_id") != clarification_id:
            raise ValueError("experience_clarification_mismatch")
    return positive_experience


def assess(
    owner: _IntakeOwner,
    key: str,
    task: dict,
    event_id: str,
    *,
    outcome: str,
    result: str,
    journal: str,
    positive_experience: dict | None,
    experience_candidates: list[str] | None,
    clarification_id: str | None,
    lookup: Callable[[str], list[dict]] | None = None,
    research: Callable[[dict, list[dict]], dict] | None = None,
    grant: str = "",
    refresh: str = "",
    no_additional_input: bool = False,
) -> tuple[list[str] | None, PendingReport | None]:
    """Validate the current turn, preserving the original binding and outstanding questions."""
    sid = owner._sid()
    if positive_experience is not None and experience_candidates is not None:
        raise ValueError("experience_inputs_conflict")
    prior = _events(owner, key, "experience_review")
    if not owner.binding:
        raise RuntimeError("standalone_session_not_started")
    binding = worker_report.context_id(owner.binding["project_id"], sid, task["task_id"], task["agent_id"])
    if positive_experience is None:
        if prior:
            # NetworkOwner reserves the normalized text only after this same stage
            # approved it. Local retry and recovery never dispatch another review.
            last = prior[-1]
            submitted = digest([outcome, journal, result, experience_candidates or []])
            if last["event"] == event_id and last.get("approved") == submitted and clarification_id is None:
                return experience_candidates, None
            if not experience_candidates and clarification_id is not None:
                positive_experience = {"context_id": binding, "items": []}
            else:
                raise ValueError("experience_clarification_required")
        elif not experience_candidates or not owner.config.get("collect_experience", True):
            if clarification_id is not None:
                raise ValueError("experience_clarification_mismatch")
            return experience_candidates, None
        else:
            worker_report.normalize_lessons(experience_candidates)
            # A bare legacy text does not supply the other required observations.
            positive_experience = {"context_id": binding, "items": [{"action": text} for text in experience_candidates]}
    if not isinstance(positive_experience, dict) or positive_experience.get("context_id") != binding:
        raise ValueError("experience_context_mismatch")
    positive_experience = _envelope(positive_experience, clarification_id)
    draft = cleaned(dict(outcome=outcome, journal=journal, result=result, positive_experience=positive_experience))
    if not isinstance(draft["journal"], str) or not isinstance(draft["result"], str) or outcome not in ("success", "failure", "unknown", "interrupted"):
        raise ValueError("invalid_experience_report")
    raw = draft["positive_experience"]
    if (
        set(raw) != {"context_id", "items"}
        or not isinstance(raw["items"], list)
        or worker_report.too_many(raw["items"])
        or not all(isinstance(item, dict) for item in raw["items"])
    ):
        raise ValueError("experience_items_limit")
    scope = digest([event_id, binding, task["borrow_id"], task.get("host_steps_v1")])
    fingerprint = digest([scope, clarification_id, draft] + ([refresh] if refresh else []) + (["no-additional-input-v1"] if no_additional_input else []))
    if no_additional_input:
        if not decision_policy.is_strict() or not prior or refresh or not clarification_id or draft != prior[-1]["draft"]:
            raise ValueError("invalid_clarification_answer")
    candidates: list[str] | None
    if prior:
        last = prior[-1]
        if last["scope"] != scope:
            raise ValueError("experience_context_mismatch")
        if last["fingerprint"] == fingerprint:
            if "catalog" in last:
                candidates = catalog_experience.approved(task, draft, last["catalog"])
                if last["review"]["state"] != "declined" or last["approved"] != digest([outcome, draft["journal"], draft["result"], candidates]):
                    raise ValueError("catalog_history_mismatch")
                return candidates, None
            return _result(last["review"], draft)
        if "final_decisions" in last["review"] or last["review"]["state"] in ("ready", "declined") or clarification_id != last["review"]["review_sha256"]:
            raise ValueError("experience_clarification_mismatch")
        if last["draft"]["outcome"] != outcome or not draft["journal"].startswith(last["draft"]["journal"]):
            raise ValueError("experience_history_mismatch")
    elif clarification_id is not None:
        raise ValueError("experience_clarification_mismatch")
    if (
        task.get("report")
        or task["state"] not in {"running", "recovery_required"}
        or not task.get("borrow_id")
        or not task.get("slice")
        or task.get("pending_observation")
    ):
        raise ValueError("experience_requires_active_borrow")
    if not lease_active(task):
        raise ExpiredDelivery(task.get("borrow_id", ""))
    if prior and not refresh and raw["items"] and prior[-1]["draft"] == draft:
        # A transport replay has already returned above. An unchanged answer
        # bound to the latest question carries no new evidence. A fact waiting
        # for independent origins may be acknowledged once, so an origin can
        # still arrive after restart. Advancing its ACK must not loop forever.
        last = prior[-1]
        if decision_policy.is_strict():
            origin_ack = len(prior) == 1 and "fact_owner" in last and bool(last["review"].get("fact_checks"))
            if not origin_ack:
                no_additional_input = True
        elif not last["review"]["questions"]:
            return _result(last["review"], draft)
    previous = [dict(row["review"], previous_experience=row["draft"]["positive_experience"]) for row in prior]
    request = _events(owner, key, "experience_request")
    payload = dict(draft, previous=previous, experience_request=request[0] if request else None)
    if no_additional_input and raw["items"]:
        if prior[-1]["review"]["state"] not in ("clarification_required", "rejected"):
            raise ValueError("invalid_clarification_answer")
        payload["no_additional_input"] = True
    evidence: dict[str, dict] = {}
    if lookup:
        peers = {
            str(i): lookup(item["result"])
            for i, item in enumerate(raw["items"])
            if item.get("type") == "fact" and isinstance(item.get("result"), str) and item["result"].strip()
        }
        if peers:
            payload["prior_facts"] = peers
            if research:
                evidence = {k: research(raw["items"][int(k)], rows) for k, rows in peers.items()}
                payload["evidence_context"] = evidence
                if refresh and (set(evidence) != {"0"} or digest(evidence["0"]["origins"]) != refresh or not evidence["0"]["origins"]):
                    raise ValueError("fact_origin_changed")
    # Only reuse a completed host result that is present in this exact draft.
    # This additional evidence is outside the worker-controlled input envelope.
    if "era-trace-comparison-v1" in draft["journal"] and any(i.get("type") == "procedure" for i in raw["items"]):
        from ..experience.trace_comparison import author_comparisons

        captures = [event for event in _events(owner, key, "host_observation") if event.get("event") == "tool_result" and event.get("output") is not None]
        comparisons = author_comparisons(captures, draft["journal"], raw["items"])
        if comparisons:
            payload["host_comparisons"] = comparisons
    oid = "fa-intake:" + fingerprint
    decision = owner.service._stage(oid, payload, lambda: _run(owner, task, oid, payload, initial=False))
    if decision.get("report_sha256") != digest(draft) or decision.get("context_id") != binding or not owner._is_active() or not lease_active(task):
        raise ValueError("experience_review_inactive")
    candidates, pending = _result(decision, draft)
    event: dict = dict(scope=scope, event=event_id, fingerprint=fingerprint, draft=draft, review=decision)
    if evidence:
        event["fact_owner"] = dict(
            task_id=task["task_id"],
            grant=grant,
            topic=next(iter(evidence.values()))["author"]["topic"],
            dependent=[
                digest(raw["items"][int(k)]["result"])
                for k, v in evidence.items()
                if v["origins"] and ("final_decisions" not in decision or decision["final_decisions"][int(k)]["decision"] == "accept")
            ],
            evidence_pins={k: digest(v["origins"]) for k, v in evidence.items()},
        )
    # A worker may decline to contribute. Its text and discarded proposals cannot
    # supply a fact. An independently signed read of a public API catalogue can.
    if (
        pending is None
        and decision["state"] == "declined"
        and outcome in ("failure", "success")
        and not raw["items"]
        and request
        and request[0].get("guidance")
        and owner.config.get("collect_experience")
        and host_steps.EVENT in task
    ):
        observations = catalog_experience.items(task)
        if observations:
            catalog_payload = dict(
                catalog_experience.draft(draft, observations), previous=[], experience_request=request[0], evidence_origin="signed_host_catalog"
            )
            catalog_oid = "fa-catalog:" + fingerprint
            reviewed = owner.service._stage(catalog_oid, catalog_payload, lambda: _run(owner, task, catalog_oid, catalog_payload, initial=False))
            if not owner._is_active() or not lease_active(task):
                raise ValueError("experience_review_inactive")
            # Only an already committed history can supply a legacy batch decision.
            if "catalog_decision_v2" not in reviewed:
                raise ValueError("catalog_review_mismatch")
            event["catalog"] = dict(items=observations, review=reviewed, capture_sha256=digest(task[host_steps.EVENT]), context_id=binding)
            candidates = catalog_experience.approved(task, draft, event["catalog"])
    if pending is None:
        event["approved"] = digest([outcome, draft["journal"], draft["result"], candidates])
    owner.service._event(oid, sid, key, "experience_review", event)
    if (
        pending is None
        and outcome == "success"
        and decision["state"] == "ready"
        and payload.get("host_comparisons")
        and len(raw["items"]) == 1
        and candidates
        and len(candidates) == 1
    ):
        from ..experience.work_order import _bind_reviewed_comparisons

        _bind_reviewed_comparisons(task, candidates[0], raw["items"][0], payload["host_comparisons"])
    return candidates, pending


def _result(review: dict, draft: dict) -> tuple[list[str] | None, PendingReport | None]:
    unresolved = review.get("unresolved", [])
    if "final_decisions" in review:
        from ..experience.strict_decision import selected

        raw = selected(draft["positive_experience"], review)
        if review["questions"] or unresolved or review["state"] != ("ready" if raw["items"] else "rejected"):
            raise ValueError("invalid_experience_review")
        return worker_report.proposals(raw, review["context_id"], draft["journal"]), None
    if review["state"] in ("ready", "declined"):
        if review["questions"] or unresolved:
            raise ValueError("invalid_experience_review")
        return worker_report.proposals(draft["positive_experience"], review["context_id"], draft["journal"]), None
    if review["state"] not in ("clarification_required", "rejected") or not (review["questions"] or unresolved):
        raise ValueError("invalid_experience_review")
    instructions = "Answer each question in its item. "
    if any("also_required" in q for q in review["questions"]):
        instructions += "Use the same supporting fact for the fields listed in also_required. "
    if unresolved:
        instructions += "The unresolved fields still block publication. Supply relevant new evidence if available. "
    if any(c.get("disposition") == "refuted" for c in review.get("fact_checks", [])):
        instructions = "Withdraw rejected observations. Do not repeat their original claim. Only answer outstanding questions for the remaining items. "
    from .fact_pending import states

    pending = PendingReport(
        state="clarification_required",
        clarification_id=review["review_sha256"],
        context_id=review["context_id"],
        round=review["round"],
        questions=review["questions"],
        publication_dispatched=False,
        admitted=[],
        instructions=instructions
        + "Preserve only the narrow, verifiable part of each observation. Return the full positive_experience with exactly context_id and items. Place clarification_id at report level only. Append observations only to the original journal. "
        + (
            "If no further information is available, repeat the unchanged report with the current clarification_id and clarification_answer='unknown' at report level for a final FA decision. "
            if decision_policy.is_strict()
            else ""
        )
        + "Return items=[] to withdraw all.",
    )
    if review.get("fact_checks"):
        pending["fact_states"] = states(review)
    if unresolved:
        pending["unresolved"] = unresolved
    return None, pending
