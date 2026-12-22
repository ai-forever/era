"""A signed public catalogue can help on an exact repeat without reopening execution."""

from __future__ import annotations

import hashlib
import json
import time

import pytest

from era.experience import borrows, host_steps, memory
from era.hosts.host_signing import sign_host_event
from tests import test_catalog_host_evidence as catalog
from tests import test_signed_step_recovery as lab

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


def _readers(model, monkeypatch, case):
    """Only alter reader responses on the fixture's Local transport. No lookup or receipt mocks."""
    complete = model.complete
    readings, reviews = [], []

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        if "[MANDATORY SOURCE REVIEW]" in system or "[REFERENCE TARGET]" in system:
            assert is_active() and time.time() < deadline
            model.counts += 1
            prompt = json.loads(user)
            if "[REFERENCE TARGET]" in system:
                decision = dict(decision="abstain", name="", fragment_id="", action_fragment_id=prompt["action_fragment_id"])
            else:
                reviews.append("source" in prompt["binding"])
                decision = dict(
                    proposal_sha256=prompt["proposal_sha256"], decision="clarify", source_name="", source_kind="", source_fragment_id="", action_fragment_id=""
                )
            return dict(
                choices=[dict(message=dict(role="assistant", content=json.dumps(decision)), finish_reason="stop")],
                usage=dict(prompt_tokens=30, completion_tokens=25),
                _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
            )

        response = complete(request, deadline=deadline, is_active=is_active)
        if "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" not in system:
            return response
        message = response["choices"][0]["message"]
        answer = json.loads(message["content"])
        frag = answer["action_fragment_id"]
        second = bool(len(readings) % 2)
        name = "Archive" if case == "different-apps" and second else "Billing"
        kind = "file" if case == "different-kinds" and second else "app"
        omit = case in ("no-name", "neither") or (case == "omit-fa" and not second) or (case == "omit-verifier" and second)
        sources = [] if omit else [dict(kind=kind, name=name, fragment_id=frag)]
        # For a unilateral omission, equivalent role wording and the exact root as
        # a subquestion allow the real two independent source reviews to run.
        same_goal = case in ("omit-fa", "omit-verifier", "different-apps", "different-kinds")
        goal = "inspect invoices" if second and not same_goal else "review invoices"
        relation = "assistant for requester" if second else "assistant for user"
        parts = [dict(goal=goal, relation=relation, constraints=[], fragment_id=frag)] if second else []
        answer.update(goal=goal, relation=relation, requested_sources=sources, subquestions=parts)
        if case == "restricted":
            answer.update(constraints=["overdue"], constraint_evidence=[dict(constraint="overdue", fragment_id=frag)])
        readings.append(sources)
        message["content"] = json.dumps(answer)
        return response

    monkeypatch.setattr(model, "complete", respond)
    return readings, reviews


def _empty_execution(delivery, fields):
    assert delivery["artifacts"] == [] and not delivery.get("execution_plan") and not delivery.get("ready_to_execute")
    status = delivery["availability"]
    assert status["status"] == "unavailable" and status["stage"] == "situation_encoding"
    assert status["error_code"] == "independent_readings_disagree" and status["automatic_retry"] is False
    assert status["disagreement_fields"] == fields
    native = borrows.delivery_receipt(delivery["borrow_id"])
    assert native["payload"]["artifacts"] == [] and not native["payload"].get("advisories")
    request = native["request"]
    assert request["eligible_versions"] == {} and request["query_enabled"] is False and request["query"] == ""
    pinned = request["refresh_snapshot"]
    assert all(pinned[key] == {} for key in ("versions", "hashes", "contracts", "source_sections", "weights"))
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


def _prepare(profile, monkeypatch, case, text, *, repeat=None):
    create, _, model = profile
    owner = lab._owner(create)
    model.seed = ("invoice", "locate invoice documentation", [], [], "")
    _signed_conditions(model, monkeypatch)
    ref = _publish(owner, text)
    readings, reviews = _readers(model, monkeypatch, case)
    owner = lab._owner(create)
    _, opened, query, first = lab._open(owner, "second", text if repeat is None else repeat)
    assert opened["experience_request"]["context_id"]
    assert len(readings) == 2
    if case in ("omit-fa", "omit-verifier"):
        assert [bool(x) for x in readings] == [case == "omit-verifier", case == "omit-fa"]
        assert reviews == [True, False]
    else:
        assert not reviews
    return owner, ref, query, first


@pytest.mark.parametrize("case", ["coordinates", "omit-fa", "omit-verifier"])
def test_prepare_catalog_advice_across_disagreement_replay_and_revocation(profile, monkeypatch, case):
    create, _, model = profile
    owner, ref, query, first = _prepare(profile, monkeypatch, case, _TASK)
    fields = _GOAL if case == "coordinates" else _SOURCE
    frozen = _empty_execution(first, fields)
    assert first["ready_to_execute"] is False and first["complete_for_known_graph"] is False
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
            assert replay["borrow_id"] == first["borrow_id"] and replay["availability"] == first["availability"]
            assert _empty_execution(replay, fields) == frozen
            if revoked:
                assert replay["advisories"] == []
            else:
                assert replay == first
            assert model.counts == calls

    _, _, _, fresh = lab._open(owner, "after-withdrawal", _TASK)
    assert fresh["borrow_id"] != first["borrow_id"] and not fresh["advisories"]
    _empty_execution(fresh, fields)


@pytest.mark.parametrize(
    "case,text,repeat,fields",
    [
        ("restricted", "Review only overdue invoices in Billing.", None, _GOAL),
        ("different-apps", "Review invoices in Billing and Archive.", None, _SOURCE),
        ("different-kinds", _TASK, None, _SOURCE),
        ("no-name", "Review the invoices.", None, _GOAL),
        ("neither", _TASK, None, _GOAL),
        ("coordinates", _TASK, "Review the recent invoices in Billing.", _GOAL),
    ],
)
def test_disagreement_does_not_authorize_unbound_catalog(profile, monkeypatch, case, text, repeat, fields):
    owner, _, query, first = _prepare(profile, monkeypatch, case, text, repeat=repeat)
    frozen = _empty_execution(first, fields)
    assert first["advisories"] == []
    assert owner.dispatch("client", query) == first
    assert _empty_execution(first, fields) == frozen
