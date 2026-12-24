"""Opt-in address continuation over the existing owner and its immutable receipts.

'guidance' is an additional namespace grant for the eligible routing constraints
and required field names. Neither the underlying card nor its title, expected
values or source may be sent via this projection. An address answer cannot be
used as evidence. Trusted host observations go through accept_host_event.
"""

from __future__ import annotations

import json
import re

from ..foundation.autonomy_journal import canonical, cleaned, digest
from ..foundation.runtime_io import is_sha256
from ..experience import borrows, long_experience, memory, practice
from ..experience.beacon_addressing import _DECLINE
from ..storage import database as db
from .network_errors import RequestError

from .network_access import NetworkContext


def _stale() -> RequestError:
    return RequestError(409, "address_context_changed")


def pending(task: dict, result: dict) -> bool:
    """A pending address or current-input question should not start a parallel factual interview."""
    return bool(result.get("clarification") or result.get("conditional_previews") or task.get("intent_answer") or result.get("availability"))


def check_live(result: dict, trace: dict, snapshot: dict) -> None:
    """Called under the same DB transaction as lease and current eligibility checks."""
    current = borrows.current_delivery(result["borrow_id"])
    if any(current.get(k) != result.get(k) for k in ("revision", "clarification", "conditional_previews", "artifacts")):
        raise _stale()
    old = current["selection_trace"].get("worker_guidance")
    if old != trace.get("worker_guidance") or not snapshot:
        raise _stale()
    if not result.get("clarification") and not result.get("conditional_previews"):
        return
    # Match the full refresh contract, including dependencies and linked sections.
    live = db.memory_rows().graph_artifacts()
    sections = db.memory_rows().section_ids()
    for aid, expected in snapshot["hashes"].items():
        row = live.get(aid)
        if not row or practice.content_hash(row) != expected:
            raise _stale()
        ref = long_experience.section_reference(aid) if aid in sections else None
        if ref != snapshot.get("source_sections", {}).get(aid):
            raise _stale()


def _label(text: str) -> bool:
    return bool(re.fullmatch(r"[\w][\w .():,+/<>=%\[\]−-]{0,159}", text) and cleaned(text) == text and not memory.injection_flags(text))


def _binding(network: NetworkContext, key: str, task: dict, reader: str) -> str:
    row = network.db.execute(
        "SELECT request_hash,query_hash,deadline FROM standalone_task_limits WHERE session_id=? AND task_key=?", (network.sid, key)
    ).fetchone()
    if not row or not row[1]:
        raise _stale()
    return digest([reader, network.sid, key, task["task_id"], task["agent_id"], task["borrow_id"], row[0], row[1], row[2]])


def _offer(network: NetworkContext, key: str, task: dict, reader: str) -> tuple[dict, dict]:
    selected = task["slice"]
    prompt = selected["clarification"]
    record = dict(
        binding=_binding(network, key, task, reader),
        revision=selected.get("revision", 0),
        native=prompt["clarification_id"],
        options=[item["choice_id"] for item in prompt["choices"]] + [prompt["decline_choice_id"]],
    )
    token = digest(record)
    groups = [set(item["constraints"]) for item in prompt["choices"]]
    common = set.intersection(*groups) if len(groups) > 1 else set(task["situation"].get("constraints", []))
    choices = []
    for item, group in zip(prompt["choices"], groups, strict=True):
        terms = sorted(group - common)
        if not all(_label(term) for term in terms):
            return record, {}
        label = " / ".join(terms) or "No additional constraint"
        if len(label) > 512:
            return record, {}
        choices.append({"id": digest([token, item["choice_id"]]), "label": label})
    if len({c["label"].casefold() for c in choices}) != len(choices):
        return record, {}
    return record, dict(
        action="clarify_address",
        clarification_id=token,
        prompt="Which constraints apply to this task?",
        choices=choices,
        decline_choice_id=digest([token, prompt["decline_choice_id"]]),
    )


def attach(network: NetworkContext, key: str, task: dict, result: dict, reply: dict, reader: str) -> None:
    """Return one next action, or a terminal status. Leave delivery_decision unchanged."""
    reply.update(revision=result.get("revision", 0), ready_to_execute=False)
    trace = result.get("selection_trace") or {}
    record: dict = {}
    action: dict = {}
    if result.get("availability") or result.get("historical"):
        state = "unavailable"
    elif task.get("intent_answer", {}).get("choice_id") == _DECLINE:
        state = "declined"
    elif (result.get("task_fact_verification") or {}).get("reason") == "independent_readings_disagree":
        state = "conflict"
    elif result.get("clarification"):
        state = "needs_address"
        record, action = _offer(network, key, task, reader)
    elif result.get("conditional_previews"):
        state = "needs_evidence"
        names = {c["fact"] for p in result["conditional_previews"] if p["diagnostic_only"] for c in p["required_checks"]}
        if names and all(_label(fact) for fact in names):
            action = {"action": "await_host", "required_checks": [{"fact": name, "source": "host"} for name in sorted(names)]}
    elif reply.get("advisories"):
        state = "advice_only"
    elif reply.get("artifacts"):
        ready = bool(result.get("ready_to_execute") is True and reply["complete_for_known_graph"] and not reply["fallback"])
        reply["ready_to_execute"] = ready
        state = "ready" if ready else "partial"
    elif reply.get("clarification"):
        state = "needs_clarification"
    elif trace.get("budget_omitted"):
        state = "partial"
    else:
        state = "empty"
    if state in ("needs_address", "needs_evidence"):
        remaining = trace.get("token_budget", 0) - trace.get("spent_tokens", 0)
        if not action or len(canonical(action).encode("utf-8")) > remaining:
            state = "partial"
        else:
            if record:
                network.owner.service.journal.append("address-offer:" + action["clarification_id"], network.sid, key, "network_address_offer", record)
            reply["next"] = action
    reply["state"] = state


def resume(network: NetworkContext, key: str, request: dict, reader: str) -> dict:
    """Apply one offered choice under the owner's lock. Duplicate answers use the existing revision."""
    token = request.get("clarification_id")
    choice = request.get("choice_id")
    revision = request.get("revision")
    if (
        not isinstance(token, str)
        or not is_sha256(token)
        or not is_sha256(choice)
        or type(revision) is not int
        or not isinstance(request.get("borrow_id"), str)
    ):
        raise RequestError(400, "invalid_address_answer")
    row = network.db.execute(
        "SELECT body,digest FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='network_address_offer'",
        ("address-offer:" + token, network.sid, key),
    ).fetchone()
    if not row or row[1] != token or digest(record := json.loads(row[0])) != token:
        raise _stale()
    owner = network.owner
    task = owner.service.session_task(network.sid, key)
    if (
        task["state"] not in ("running", "recovery_required")
        or task.get("pending_observation")
        or task.get("borrow_id") != request["borrow_id"]
        or revision != record["revision"]
        or record["binding"] != _binding(network, key, task, reader)
    ):
        raise _stale()
    native = next((v for v in record["options"] if digest([token, v]) == choice), None)
    if not native:
        raise _stale()
    answer = dict(clarification_id=record["native"], choice_id=native)
    selected = task["slice"]
    current = selected.get("revision", 0)
    if task.get("intent_answer") == answer:
        # Only the address revision and its own optional fact projection are part of
        # this answer. Another host change requires a new query for the fresh revision.
        fact = (task.get("fact_checks") or [{}])[-1]
        if current != revision + 1 and not (current == revision + 2 and fact.get("answer") == answer and fact.get("final_revision") == current):
            raise _stale()
    else:
        if current != revision or (selected.get("clarification") or {}).get("clarification_id") != record["native"]:
            raise _stale()
        # Validate permissions, live set and freshness even for a prompt with no body.
        if owner.service._trusted_situation(task["situation"], session_id=network.sid, task_key=key) != task["situation"]:
            raise _stale()
        network._delivery(selected, task["situation"], guidance=True)
    result = owner.clarify_address(key, clarification_id=record["native"], choice_id=native)
    return network._validated_delivery(key, result, guidance=reader)
