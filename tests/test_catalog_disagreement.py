"""A signed public catalogue can help on an exact repeat without reopening execution."""

from __future__ import annotations

import hashlib
import json

import pytest

from era.experience import borrows, host_steps, memory
from era.hosts.host_signing import sign_host_event
from tests import test_catalog_host_evidence as catalog
from tests import test_signed_step_recovery as lab
from tests.test_dual_labels_postgres import FinalRead

profile = lab.profile
pytestmark = lab.pytestmark

_TASK = "Review the invoices in Billing."
_GOAL = ["goal", "relation", "subquestions"]
_SOURCE = ["relation", "sources", "subquestions"]


def _publish(owner, text):
    scope, opened, _, delivery = lab._open(owner, "first", text)
    assert not delivery["artifacts"] and not delivery["advisories"]
    binding = dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=delivery["borrow_id"])
    capture = host_steps.summarize(binding, [catalog.GET])
    event = dict(opened["observation_scope"], event_id="public-read", observation=capture)
    assert not owner.owner.accept_host_event(sign_host_event(owner.owner.host_key_path, event))["replayed"]
    blank = dict(context_id=opened["experience_request"]["context_id"], items=[])
    request = dict(
        scope, action="report", operation="first-report", outcome="failure", result="Incomplete", journal="Private attempt.", positive_experience=blank
    )
    followup = owner.dispatch("client", request)
    assert followup["state"] == "clarification_required"
    request["clarification_id"] = followup["clarification_id"]
    receipt = owner.dispatch("client", request)
    assert receipt["state"] == "completed" and receipt["report_accepted"] is True
    (ref,) = receipt["admitted"]
    (candidate,) = receipt["candidates"]
    assert candidate["decision"] == "accepted"
    assert ref == dict(id=candidate["id"], version=candidate["version"])
    return ref


def _readers(model, monkeypatch, case, decision):
    """Alter only local model traffic. The signed catalogue and lookups stay real."""
    complete = model.complete
    audit = FinalRead(model)

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        if "[BASTION FINAL READ]" in system:
            assert "billing.list_invoices" not in user and "Private attempt" not in user
            return audit.respond(request, decision, deadline=deadline, is_active=is_active)
        response = complete(request, deadline=deadline, is_active=is_active)
        if "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" not in system:
            return response
        message = response["choices"][0]["message"]
        answer = json.loads(message["content"])
        frag = answer["action_fragment_id"]
        second = bool(len(audit.readers) % 2)
        name = "Archive" if case == "different-apps" and second else "Billing"
        kind = "file" if case == "different-kinds" and second else "app"
        omit = case in ("no-name", "neither") or (case == "omit-fa" and not second) or (case in ("omit-verifier", "split-obligations") and second)
        sources = [] if omit else [dict(kind=kind, name=name, fragment_id=frag)]
        same_goal = case in ("omit-fa", "omit-verifier", "split-obligations", "different-apps", "different-kinds")
        goal = "inspect invoices" if second and not same_goal else "review invoices"
        relation = "assistant for requester" if second else "assistant for user"
        # Cover either reader retaining the whole source + obligation, and a
        # split where no complete reading can be selected without rewriting.
        has_part = not second if case == "omit-verifier" else second
        parts = [dict(goal=goal, relation=relation, constraints=[], fragment_id=frag)] if has_part else []
        answer.update(goal=goal, relation=relation, requested_sources=sources, subquestions=parts)
        if case == "restricted":
            answer.update(constraints=["overdue"], constraint_evidence=[dict(constraint="overdue", fragment_id=frag)])
        audit.record(answer)
        message["content"] = json.dumps(answer)
        return response

    monkeypatch.setattr(model, "complete", respond)
    return audit


def _empty_execution(delivery):
    assert delivery["artifacts"] == [] and not delivery.get("execution_plan") and not delivery.get("ready_to_execute")
    native = borrows.delivery_receipt(delivery["borrow_id"])
    assert native["payload"]["artifacts"] == [] and not native["payload"].get("advisories")
    return native


def _signed_conditions(model, monkeypatch):
    complete = model.complete

    def respond(request, *, deadline, is_active):
        response = complete(request, deadline=deadline, is_active=is_active)
        if "[ТИПИЗАЦИЯ]" in request["messages"][0]["content"]:
            message = response["choices"][0]["message"]
            answer = json.loads(message["content"])
            answer["beacon"]["pre"] = [
                dict(fact="source.app.id", op="eq", value="billing"),
                dict(fact="public API catalogue endpoint", op="eq", value="GET /api_docs/api_descriptions"),
            ]
            message["content"] = json.dumps(answer)
        return response

    monkeypatch.setattr(model, "complete", respond)


def test_same_documented_app_preserves_executable_source_conflict(profile, monkeypatch):
    create, _, model = profile
    owner = lab._owner(create)
    model.seed = ("invoice", "locate invoice documentation", [], [], "")
    _signed_conditions(model, monkeypatch)
    ref = _publish(owner, _TASK)
    complete = model.complete

    def read(request, *, deadline, is_active):
        response = complete(request, deadline=deadline, is_active=is_active)
        if "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" in request["messages"][0]["content"]:
            message = response["choices"][0]["message"]
            answer = json.loads(message["content"])
            answer["requested_sources"] = [dict(kind="app", name="Billing", fragment_id=answer["action_fragment_id"])]
            message["content"] = json.dumps(answer)
        return response

    monkeypatch.setattr(model, "complete", read)
    owner = lab._owner(create)
    _, _, query, first = lab._open(owner, "another", _TASK)
    assert not first["artifacts"] and not first.get("execution_plan") and not first.get("availability")
    receipt = borrows.delivery_receipt(first["borrow_id"])
    assert receipt["request"]["situation"]["source_conflicts"] == {ref["id"]: ref["version"]}
    (notice,) = first["advisories"]
    assert notice["id"] == ref["id"] and notice["executable"] is False
    assert owner.dispatch("client", query) == first


def _prepare(profile, monkeypatch, case, text, *, decision, fields, repeat=None):
    create, _, model = profile
    owner = lab._owner(create)
    model.seed = ("invoice", "locate invoice documentation", [], [], "")
    _signed_conditions(model, monkeypatch)
    ref = _publish(owner, text)
    audit = _readers(model, monkeypatch, case, decision)
    owner = lab._owner(create)
    request = text if repeat is None else repeat
    _, opened, query, first = lab._open(owner, "second", request)
    assert opened["experience_request"]["context_id"]
    assert len(audit.readers) == 2
    ((packet, verdict),) = audit.decisions
    assert packet["request"] == request and packet["disagreement_fields"] == fields
    assert verdict["decision"] == first["fa_read"] == decision
    if case in ("omit-fa", "omit-verifier", "split-obligations"):
        assert [bool(x["requested_sources"]) for _, x in audit.readers] == [case != "omit-fa", case == "omit-fa"]
    eligible = [] if case in ("split-obligations", "different-apps", "different-kinds") else ["fa" if case == "omit-verifier" else "verifier"]
    assert packet["eligible_readings"] == eligible
    return owner, ref, query, first, opened["observation_scope"]["task_key"], audit


@pytest.mark.parametrize("case", ["coordinates", "omit-fa", "omit-verifier"])
def test_prepare_catalog_advice_across_disagreement_replay_and_revocation(profile, monkeypatch, case):
    create, _, model = profile
    fields = _GOAL if case == "coordinates" else _SOURCE
    decision = "fa" if case == "omit-verifier" else "verifier"
    owner, ref, query, first, _, audit = _prepare(profile, monkeypatch, case, _TASK, decision=decision, fields=fields)
    frozen = _empty_execution(first)
    assert not first.get("availability")
    assert first["ready_to_execute"] is False and first["complete_for_known_graph"] is False
    situation = frozen["request"]["situation"]
    audit.assert_bound(situation)
    assert situation["source_conflicts"] == {ref["id"]: ref["version"]}
    assert [s["name"] for s in situation["encoding_evidence"]["review"]["sources"]] == ["Billing"]
    (notice,) = first["advisories"]
    assert (notice["id"], notice["version"]) == (ref["id"], ref["version"])
    assert notice["mode"] == "advice_only" and notice["executable"] is False
    assert "billing.list_invoices, billing.show_invoice" in notice["body"] and "documentation only" in notice["body"]
    assert "Private attempt" not in json.dumps(notice) and "Incomplete" not in json.dumps(notice)
    assert notice["content_sha256"] == hashlib.sha256(notice["body"].encode()).hexdigest()

    calls = model.counts
    for revoked in (False, True):
        if revoked:
            assert memory.revoke(ref["id"], "Withdraw prior documentation")["revoked"]
        for restart in (False, True):
            if restart:
                owner = lab._owner(create)
            replay = owner.dispatch("client", query)
            assert replay["borrow_id"] == first["borrow_id"] and not replay.get("availability")
            assert _empty_execution(replay) == frozen
            if revoked:
                assert replay["advisories"] == []
            else:
                assert replay == first
            assert model.counts == calls

    _, _, _, fresh = lab._open(owner, "after-withdrawal", _TASK)
    assert fresh["borrow_id"] != first["borrow_id"] and not fresh["advisories"]
    _empty_execution(fresh)
    assert len(audit.decisions) == 2


@pytest.mark.parametrize(
    "case,text,repeat,fields",
    [
        ("restricted", "Review only overdue invoices in Billing.", None, _GOAL),
        ("split-obligations", _TASK, None, _SOURCE),
        ("different-apps", "Review invoices in Billing and Archive.", None, _SOURCE),
        ("different-kinds", _TASK, None, _SOURCE),
        ("no-name", "Review the invoices.", None, _GOAL),
        ("neither", _TASK, None, _GOAL),
        ("coordinates", _TASK, "Review the recent invoices in Billing.", _GOAL),
    ],
)
def test_disagreement_does_not_authorize_unbound_catalog(profile, monkeypatch, case, text, repeat, fields):
    create, _, model = profile
    owner, _, query, first, key, audit = _prepare(profile, monkeypatch, case, text, repeat=repeat, decision="reject", fields=fields)
    assert first["state"] == "declined" and first["delivery_decision"] == "no"
    assert first["artifacts"] == first["advisories"] == [] and "borrow_id" not in first
    assert not first["automatic_retry"] and not first["ready_to_execute"] and not first.get("execution_plan")
    # The private failure receipt remains empty even for a signed exact repeat.
    bid = owner.owner.service.session_task(owner.sid, key)["borrow_id"]
    frozen = borrows.delivery_receipt(bid)
    audit.assert_blocked(frozen)
    request = frozen["request"]
    assert request["eligible_versions"] == {} and request["query_enabled"] is False and request["query"] == ""
    pinned = request["refresh_snapshot"]
    assert all(pinned[key] == {} for key in ("versions", "hashes", "contracts", "source_sections", "weights"))
    calls = model.counts
    assert owner.dispatch("client", query) == first
    assert lab._owner(create).dispatch("client", query) == first
    assert borrows.delivery_receipt(bid) == frozen and model.counts == calls


def test_final_fa_selection_still_requires_exact_repeat_for_catalog_advice(profile, monkeypatch):
    owner, ref, query, first, _, audit = _prepare(
        profile,
        monkeypatch,
        "coordinates",
        _TASK,
        repeat="Review the recent invoices in Billing.",
        decision="verifier",
        fields=_GOAL,
    )
    receipt = _empty_execution(first)
    situation = receipt["request"]["situation"]
    audit.assert_bound(situation)
    assert situation["source_conflicts"] == {ref["id"]: ref["version"]}
    assert first["advisories"] == [] and first["delivery_decision"] == "no"
    assert owner.dispatch("client", query) == first
