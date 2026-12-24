"""Read-only network delivery of attributed statements with one task-bound clarification."""

from __future__ import annotations

from .recall_advice import _RecallOwner

import json
from typing import NoReturn, Protocol

from ..core import fact_binding, fact_lookup, fact_scope, evidence_policy, decision_policy, read_paraphrase
from ..core.fact_vocabulary import directed_fact
from ..core.read_policy import current_policy, simple_question, single_read, single_eligible
from ..experience import fact_trust, weights
from ..models import llm
from . import fact_origins, fact_review, fact_shared_review, fact_sources
from .autonomy import cleaned, digest
from .network_errors import RequestError


class _FactOwner(_RecallOwner, Protocol):
    def _expired(self, key: str) -> bool: ...

    def _delivery(self, result: dict, situation: dict) -> dict: ...


def _event(network: _FactOwner, key: str, eid: str) -> dict | None:
    row = network.db.execute(
        "SELECT body,digest FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='network_fact_read'", (eid, network.sid, key)
    ).fetchone()
    if not row:
        return None
    data = json.loads(row[0])
    if row[1] != digest(data):
        raise RequestError(409, "fact_context_changed")
    return data


def _save(network: _FactOwner, key: str, eid: str, data: dict) -> None:
    network.owner.service.journal.append(eid, network.sid, key, "network_fact_read", data)


def _stale() -> NoReturn:
    raise RequestError(409, "fact_context_changed")


def deny(reply: dict, reason: str) -> None:
    """Report a final strict denial without exposing private evidence, text or identifiers."""
    if decision_policy.is_strict():
        reply.update(fact_decision="no", fact_reason=reason)


def _conclude(target: dict, record: dict) -> None:
    """Emit the same binary result for first delivery and replay, never for a question."""
    if not decision_policy.is_strict() or record.get("prompt"):
        return
    if record.get("delivery"):
        target["fact_decision"] = "yes"
        return
    issue = record.get("review", {}).get("decision")
    evidence = record.get("evidence", {}).get("reason")
    if record.get("review_error"):
        reason = "review_unavailable"
    elif evidence in ("competing_evidence", "mixed_scope"):
        reason = "conflicting_evidence"
    elif issue in ("restriction", "invalid", "different", "contradiction", "clarify"):
        reason = {
            "restriction": "restricted",
            "invalid": "unverified_review",
            "different": "claim_mismatch",
            "contradiction": "claim_mismatch",
            "clarify": "insufficient_context",
        }[issue]
    else:
        reason = {
            "declined": "declined",
            "budget": "budget",
            "restricted": "restricted",
            "unknown_relation": "unsupported_relation",
            "insufficient_context": "insufficient_context",
            "empty": "no_matching_evidence",
        }.get(record["status"], "insufficient_evidence")
    deny(target, reason)


def _attach(reply: dict, record: dict, cards: list[dict]) -> None:
    if record.get("delivery") and not evidence_policy.permits(record["status"], record.get("evidence", {})):
        reply["fact_status"] = "needs_evidence"
        deny(reply, "insufficient_evidence")
        return
    if record.get("prompt"):
        reply["clarification"] = record["prompt"]
    if record["status"] in {"clarify", "declined", "insufficient_context", "needs_evidence", "attributed", "confirmed", "budget"}:
        reply["fact_status"] = record["status"]
    if record["status"] in {"restricted", "unknown_relation"}:
        reply.update(fact_status="restricted", fact_reason=record["status"])
    if record.get("delivery"):
        card = next((c for c in cards if c["id"] == record["delivery"]["id"]), None)
        if not card:
            _stale()
        item = fact_lookup.advisory(card, record["status"])
        if any(item[k] != v for k, v in record["delivery"].items()):
            _stale()
        reply.update(advisories=[item], ready_to_execute=False, complete_for_known_graph=False)
        reply["fact_evidence"] = evidence_policy.basis(record["status"], record.get("evidence", {}))
    _conclude(reply, record)


def _decide(network: _FactOwner, key: str, task: dict, eid: str, record: dict, cards: list[dict], answer: str) -> str:
    situation = task["situation"]
    field = record["field"]
    if field and decision_policy.declined(answer):
        return "declined"
    neutral = bool(field) and decision_policy.neutral_answer(answer)
    if neutral:
        record["ignored_reply"] = True
    state, chosen, reasons = fact_lookup.select(cards, situation, task["envelope"]["text"], field=field, answer=answer)
    text = task["envelope"]["text"]
    semantic = read_paraphrase.is_semantic(situation)
    if semantic and not decision_policy.is_strict():
        return "needs_evidence"
    shared = state in {"restricted", "empty"} and fact_shared_review.nominate(cards, task, record)
    if shared:
        # Keep the lexical objection on the owner's ledger. A nomination still
        # passes the normal trust, evidence, budget and post-review pin checks.
        record["nomination"] = dict(route="shared-observation-v1", initial=state, reasons=reasons)
        state, chosen, reasons = "selected", cards, {}
    elif decision_policy.is_strict() and (semantic or state == "empty" and "other_relation" in reasons.values() or field == "intent"):
        if not single_read(situation) and single_eligible(text, situation):
            state, chosen, reasons = fact_lookup.select(cards, situation, text, field=field, answer=answer, review_only=True)
        elif semantic:
            return "needs_evidence"
    record["chosen_ids"] = sorted(c["id"] for c in chosen)
    for aid, reason in reasons.items():
        record["versions"][aid]["reason"] = reason
    if neutral and state in {"subject", "period"} and len({fact_lookup.scope_key(c) for c in chosen}) == 1:
        # Only nominate the single remaining explicit scope. The final FA sees the full qualification.
        state = "selected"
    if state in {"subject", "period"}:
        if field or (single_read(situation) and current_policy() == "single"):
            return "insufficient_context"
        prompt = fact_review.question(network, key, task, eid, state, chosen)
        if not prompt:
            return "insufficient_context"
        record["prompt"] = prompt
        return "clarify"
    if state != "selected":
        return "insufficient_context" if field and state == "empty" else state
    verdict = fact_trust.resolve(chosen, native_reputation=weights.fact_signals(chosen), owner_evidence=fact_origins.checked(chosen))
    record["evidence"] = verdict["diagnostics"]
    record["evidence_intent"] = evidence_policy.request_intent(text)
    if verdict["ids"] and not evidence_policy.permits_for_request(verdict["state"], verdict["diagnostics"], text):
        if not evidence_policy.permits(verdict["state"], verdict["diagnostics"]):
            return "needs_evidence"
        if not evidence_policy.can_clarify(text):
            return "needs_evidence"
        if not field and not single_read(situation):
            record["prompt"] = dict(
                clarification_id=eid,
                field="evidence_intent",
                answer_format="phrase",
                may_decline=True,
                question="Do you want the attributed account (reported) or independent confirmation (confirmed)?",
            )
            return "clarify"
        if field != "evidence_intent" or fact_binding.norm(answer) not in {"reported", "сообщение источника"}:
            return "needs_evidence"
        record["evidence_intent"] = "attributed"
    if not verdict["ids"]:
        # A tie in the same scope or an ambiguous property is not a malformed quote.
        return "needs_evidence"
    risky = (
        shared
        or bool(field)
        or not simple_question(task["envelope"]["text"])
        or len(chosen) > 1
        or any(c["has_requirements"] or not c["literal"] or c["claim"]["polarity"] != "positive" for c in chosen)
    )
    if risky:
        if single_read(situation) and current_policy() == "single":
            return "needs_evidence"
        winning_ids = set(verdict["ids"])
        selected = [c for c in chosen if c["id"] in winning_ids]
        alternatives = [c for c in chosen if c["id"] not in winning_ids]
        if shared:
            review = fact_shared_review.check(network, key, task, "shared-review:" + digest(eid), selected[0])
        else:
            review = fact_review.check(network, key, task, "fact-review:" + digest(eid), selected, field, answer, alternatives=alternatives)
        record["review"] = review
        if review["decision"] == "clarify" and not field:
            prompt = fact_review.intent(network, key, task, eid, chosen)
            if prompt:
                record["prompt"] = prompt
                return "clarify"
        if review["decision"] != "supported":
            return "needs_evidence"
    for card in chosen:
        assertion = card["claim"]
        # The owner already checked the complete source at receipt collection.
        # Direct, unpinned callers still get the local check on the supplied quote.
        if not card.get("source_check") and not fact_scope.assess(assertion["statement"], card["quote"], card["quote"], claim=assertion).allowed:
            return "needs_evidence"
        if assertion["polarity"] != "positive" or fact_binding.explicit_denial(assertion["statement"]):
            # Real objections in this resolved subject, property and period remain
            # material even when an alternative has lower evidential weight.
            return "needs_evidence"
    winner = next(c for c in chosen if c["id"] == verdict["ids"][0])
    item = fact_lookup.advisory(winner, verdict["state"])
    if (len(json.dumps(item, ensure_ascii=False).encode()) + 3) // 4 + 16 > record["budget"]:
        return "budget"
    record["delivery"] = {k: item[k] for k in ("id", "version", "content_sha256")}
    record["basis"] = evidence_policy.basis(verdict["state"], verdict["diagnostics"])
    record["versions"][winner["id"]]["reason"] = "delivered"
    return verdict["state"]


def _active(network: _FactOwner, key: str, task: dict, bid: str) -> bool:
    return (
        task.get("state") == "running"
        and task.get("borrow_id") == bid
        and not task.get("report")
        and not network._expired(key)
        and not network.db.execute("SELECT 1 FROM network_publications WHERE task=?", (key,)).fetchone()
    )


def _dependencies(cards: list[dict], record: dict) -> str:
    """Only direct answers can narrow the replay pins. Prompts and prior formats keep the full snapshot."""
    if not record.get("subject_bound"):
        return fact_sources.pins(cards)
    aid = record["delivery"]["id"]
    winner = next((c for c in cards if c["id"] == aid), None)
    if not winner:
        return ""
    return fact_sources.pins(cards, winner["claim"]["subject"])


def enrich(network: _FactOwner, key: str, task: dict, result: dict, reply: dict, budget: int, *, parent: dict | None = None, answer: str = "") -> None:
    """Build a sealed, owner-only decision. A replay may narrow, never expand, visibility."""
    bid = reply["borrow_id"]
    situation = task["situation"]
    directed = directed_fact(situation.get("goal", ""), situation.get("relation", ""))
    if (
        not situation.get("encoding_evidence")
        or any(
            situation.get(k)
            for k in ("subquestions", "coverage", "unresolved_discriminators", "batch_restriction", "source_conflicts", "selected_address", "route_choices")
        )
        or task["envelope"].get("eligible_versions") is not None
        or "[redacted]" in json.dumps(task["envelope"])
        or any(
            result.get(k) or reply.get(k)
            for k in ("availability", "artifacts", "task_fact_verification", "clarification", "execution_plan", "fallback", "historical")
        )
        or not _active(network, key, task, bid)
    ):
        if parent:
            _stale()
        if directed and not result.get("clarification") and not reply.get("clarification"):
            deny(reply, "read_not_applicable")
        return
    context = digest([network.namespace, network.sid, key, task["agent_id"], task["task_id"], task["envelope"], situation, bid, budget])
    if decision_policy.is_strict():
        context = digest(["strict-read-v2", context])
    elif read_paraphrase.is_semantic(situation):
        if parent:
            _stale()
        reply["fact_status"] = "needs_evidence"
        return
    initial = "fact:" + context
    eid = "fact-answer:" + context if parent else initial
    if parent and (parent["context"] != context or parent["prompt"]["clarification_id"] != initial):
        _stale()
    prior = _event(network, key, eid)
    if not parent and prior and prior.get("prompt"):
        completed = _event(network, key, "fact-answer:" + context)
        if completed:
            prior = completed
    cards, versions = fact_sources.collect(network, key, task, bid)
    if not versions and not parent and not prior:
        if directed:
            deny(reply, "no_matching_evidence")
        return
    pins = _dependencies(cards, prior or {})
    if (prior and (prior["context"] != context or prior["pins"] != pins)) or (parent and parent["pins"] != pins):
        if parent:
            _stale()
        reply.update(fact_status="needs_evidence", fact_reason="fact_context_changed")
        deny(reply, "fact_context_changed")
        return
    if prior:
        if parent and prior["answer_sha256"] != digest(answer):
            raise RequestError(409, "clarification_already_answered")
        _attach(reply, prior, cards)
        return
    record = dict(
        context=context,
        pins=pins,
        versions=versions,
        borrow_id=bid,
        budget=budget,
        policy=current_policy(),
        decision_mode="strict" if decision_policy.is_strict() else "soft",
        single=single_read(situation),
        field="",
        answer_sha256=digest(answer),
    )
    if parent:
        record.update(field=parent["prompt"]["field"], parent=initial, answer=answer)
    if not cards:
        record["status"] = "empty"
    else:
        # A crash during a dispatch cannot authorize a duplicate provider call.
        pending = "fact-start:" + digest(eid)
        if _event(network, key, pending):
            _stale()
        _save(network, key, pending, dict(operation=eid, context=context, pins=pins, answer_sha256=digest(answer)))
        try:
            record["status"] = _decide(network, key, task, eid, record, cards, answer)
        except llm.LLMError as error:
            # Unknown transport outcomes are never evidence, and are not resent on replay.
            record.update(status="needs_evidence", review_error=type(error).__name__)
        if record.get("delivery") and not parent:
            subjects = {fact_binding.norm(c["claim"]["subject"]) for c in cards if c["id"] in record.get("chosen_ids", ())}
            if len(subjects) == 1:
                record["subject_bound"] = True
                record["pins"] = _dependencies(cards, record)
        if record.get("prompt") or record.get("review") or record.get("delivery"):
            fresh = network.owner.service.session_task(network.sid, key)
            if (
                not _active(network, key, fresh, bid)
                or fresh["situation"] != situation
                or fresh["envelope"] != task["envelope"]
                or _dependencies(fact_sources.collect(network, key, fresh, bid)[0], record) != record["pins"]
            ):
                _stale()
    for entry in versions.values():
        if entry["reason"] == "eligible":
            entry["reason"] = "corroborating_or_alternative" if record.get("delivery") else record["status"]
    record["delivered"] = int("delivery" in record)
    _conclude(record, record)
    _save(network, key, eid, record)
    _attach(reply, record, cards)


def resume(network: _FactOwner, key: str, clarification_id: str, answer: str) -> dict:
    """Reply only to a currently open request owned by this exact network principal."""
    parent = _event(network, key, clarification_id)
    if (
        not parent
        or not parent.get("prompt")
        or parent["prompt"]["clarification_id"] != clarification_id
        or not network.owner.config.get("recall_advice")
        or parent["policy"] != current_policy()
        or answer != cleaned(answer)
        or len(answer.splitlines()) != 1
    ):
        _stale()
    task = network.owner.service.session_task(network.sid, key)
    if not _active(network, key, task, parent["borrow_id"]):
        _stale()
    result = network.owner.query(key, query=None, budget=parent["budget"])
    reply = network._delivery(result, task["situation"])
    reply["advisories"] = []
    enrich(network, key, task, result, reply, parent["budget"], parent=parent, answer=answer)
    if network._expired(key):
        raise RequestError(410, "task_expired")
    return reply
