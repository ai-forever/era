"""Selecting a second route must not discard the first route's evidence."""

import json
import time

import pytest

from era.foundation.semantic_protocol import SCHEMA
from . import test_network_receipt_recovery as lab
from .test_beta_choice_facts import CAPACITY
from .test_semantic_fields import _reading

profile = lab.profile
pytestmark = lab.pytestmark
RANGE = "declared.number.meter.range"


def _seed(owner, transport, goal, field, minimum, labels, statement, body):
    transport.seed = (goal, goal, [dict(fact=field, op="gte", value=minimum)], labels, "")
    transport.plan = {"goal": goal}
    owner.open_task(goal, statement, deadline=time.time() + 540, class_hint="dispatch")
    assert not owner.query(goal)["artifacts"]
    report = owner.submit_report(goal, outcome="success", journal=statement, result=body, experience_candidates=[body])
    (card,) = report["publication_receipt"]["accepted_versions"]
    return card["id"], card["version"]


def _readers(monkeypatch, transport, text, meter):
    complete = transport.complete
    reads = []
    transport.plan = {"goal": "audit"}

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        if "era-semantic-fields-v1" not in system:
            result = complete(request, deadline=deadline, is_active=is_active)
            if "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" in system:
                message = result["choices"][0]["message"]
                data = json.loads(message["content"])
                fid = json.loads(user)["fragments"][-1]["fragment_id"]
                data["subquestions"] = [dict(fragment_id=fid, goal="summary", relation="dispatch", constraints=[])]
                message["content"] = json.dumps(data)
            return result
        assert is_active() and time.time() < deadline
        transport.counts += 1
        query = json.loads(user)
        (field,) = [row["field"] for row in query["fields"]]
        reads.append(field)
        subject, value = {CAPACITY: ("tank", 37), RANGE: ("meter", meter)}[field]
        answer = dict(schema=SCHEMA, entities=[], claims=[])
        if value is not None:
            _, answer = _reading(text, subject, field, "parameter", str(value), value)
            fid = next(f["fragment_id"] for f in query["fragments"] if subject in f["text"])
            for row in answer["entities"] + answer["claims"]:
                row["fragment_id"] = fid
        answer["coverage"] = [f["fragment_id"] for f in query["fragments"]]
        return dict(
            choices=[dict(message=dict(role="assistant", content=json.dumps(answer)), finish_reason="stop")],
            usage=dict(prompt_tokens=30, completion_tokens=25),
            _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
        )

    monkeypatch.setattr(transport, "complete", respond)
    return reads


@pytest.mark.parametrize("meter", [72, 69, None])
def test_choice_adds_only_missing_field_and_replays(profile, monkeypatch, meter):
    create, _, transport = profile
    owner = create().owner
    first = _seed(owner, transport, "audit", CAPACITY, 35, [], "Prepare a tank audit.", "Record the capacity and verify the tank's volume in the audit.")
    second = _seed(
        owner, transport, "summary", RANGE, 70, ["CSV"], "Prepare a CSV meter summary.", "Export instrument test results as CSV and check each column."
    )
    text = "Prepare an audit for a tank of capacity 37. Prepare a summary for a meter" + ("." if meter is None else f" of range {meter}.")
    reads = _readers(monkeypatch, transport, text, meter)
    start = transport.counts
    owner.open_task("both", text, deadline=time.time() + 540, class_hint="dispatch")
    initial = owner.query("both")
    assert [(c["id"], c["version"]) for c in initial["artifacts"]] == [first]
    assert initial["partial_instruction"] and reads == [CAPACITY, CAPACITY]
    original = owner.service.session_task(owner._sid(), "both")["situation"]["fact_evidence"][CAPACITY]
    prompt = initial["clarification"]
    (choice,) = prompt["choices"]
    params = dict(clarification_id=prompt["clarification_id"], choice_id=choice["choice_id"])
    result = owner.clarify_address("both", **params)
    assert reads == [CAPACITY, CAPACITY, RANGE, RANGE]
    expected = [first, second] if meter == 72 else [first]
    assert sorted((c["id"], c["version"]) for c in result["artifacts"]) == sorted(expected)
    assert bool(result.get("partial_instruction")) == (meter != 72)
    assert (result.get("ready_to_execute") is False) == (meter != 72)
    situation = owner.service.session_task(owner._sid(), "both")["situation"]
    assert situation["fact_evidence"][CAPACITY] == original
    assert situation["facts"].get(RANGE) == meter and (RANGE in situation["fact_evidence"]) == (meter is not None)
    calls = transport.counts
    attempts = owner.model_call_summary("both")["model_calls"]
    assert len({call["attempt_id"] for call in attempts}) == len(attempts) == calls - start
    restarted = create().owner
    replay = restarted.clarify_address("both", **params)
    assert replay["borrow_id"] == initial["borrow_id"] == result["borrow_id"]
    assert replay["artifacts"] == result["artifacts"] == restarted.query("both")["artifacts"]
    assert restarted.model_call_summary("both")["model_calls"] == attempts
    assert transport.counts == calls
