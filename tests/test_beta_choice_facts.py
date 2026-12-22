"""Selecting a route can expose a prerequisite, but cannot supply its evidence."""

import json
import time

import pytest

from era.foundation.semantic_protocol import SCHEMA
from . import test_network_receipt_recovery as lab
from .test_semantic_fields import _reading

profile = lab.profile
pytestmark = lab.pytestmark
CAPACITY = "declared.number.tank.capacity"
FORMAT = "declared.string.output.format"


def _readers(monkeypatch, transport, task, field, value):
    complete = transport.complete
    reads = []

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        if "era-semantic-fields-v1" not in system:
            return complete(request, deadline=deadline, is_active=is_active)
        assert is_active() and time.time() < deadline
        transport.counts += 1
        data = json.loads(user)
        assert [f["field"] for f in data["fields"]] == [field]
        (fragment,) = data["fragments"]
        assert fragment["text"] == task
        reads.append(system)
        fid = fragment["fragment_id"]
        if value is None:
            answer = dict(schema=SCHEMA, entities=[], claims=[], coverage=[fid])
        else:
            _, answer = _reading(task, "tank", field, "parameter", str(value), value)
            answer["coverage"] = [fid]
            for row in answer["entities"] + answer["claims"]:
                row["fragment_id"] = fid
        return dict(
            choices=[dict(message=dict(role="assistant", content=json.dumps(answer)), finish_reason="stop")],
            usage=dict(prompt_tokens=30, completion_tokens=25),
            _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
        )

    monkeypatch.setattr(transport, "complete", respond)
    return reads


@pytest.mark.parametrize(
    "field,value,decline,deliver",
    [
        (CAPACITY, 37, False, True),
        (CAPACITY, 35, False, True),
        (CAPACITY, 34, False, False),
        (CAPACITY, None, False, False),
        (CAPACITY, 37, True, False),
        (FORMAT, None, False, False),
    ],
)
def test_choice_verifies_only_original_parameters_and_replays(profile, monkeypatch, field, value, decline, deliver):
    create, _, transport = profile
    s = create().owner
    deadline = time.time() + 540.375
    condition = dict(fact=CAPACITY, op="gte", value=35) if field == CAPACITY else dict(fact=FORMAT, op="eq", value="CSV")
    transport.seed = ("audit", "enrol", [condition], ["CSV"], "")
    s.open_task("seed", "Prepare a CSV audit of the tank.", deadline=deadline, class_hint="dispatch")
    assert not s.query("seed")["artifacts"]
    report = s.submit_report(
        "seed",
        outcome="success",
        journal="Checked the tank and prepared the report.",
        result="CSV report",
        experience_candidates=["Record the tank in the audit and verify the exported CSV row."],
    )
    (accepted,) = report["publication_receipt"]["accepted_versions"]
    task = "Prepare the tank audit." if value is None else f"Prepare the audit for a tank of capacity {value}."
    reads = _readers(monkeypatch, transport, task, field, value)
    s.open_task("read", task, deadline=deadline, class_hint="dispatch")
    initial = s.query("read")
    assert not initial["artifacts"] and not reads
    prompt = initial["clarification"]
    (choice,) = prompt["choices"]
    assert field in choice["scope"][0]["required_conditions"]
    params = dict(clarification_id=prompt["clarification_id"], choice_id=prompt["decline_choice_id"] if decline else choice["choice_id"])
    result = s.clarify_address("read", **params)
    expected = [(accepted["id"], accepted["version"])] if deliver else []
    assert [(c["id"], c["version"]) for c in result["artifacts"]] == expected
    assert len(set(reads)) == len(reads) == (0 if decline else 2)
    situation = s.service.session_task(s._sid(), "read")["situation"]
    assert situation["facts"].get(field) == (None if decline else value)
    assert (field in situation.get("fact_evidence", {})) == (value is not None and not decline)
    if not decline and value is None:
        (preview,) = result["conditional_previews"]
        assert preview["diagnostic_only"] and preview["required_checks"][0]["fact"] == field
    calls = transport.counts
    restarted = create().owner
    repeated = restarted.clarify_address("read", **params)
    assert repeated["borrow_id"] == result["borrow_id"] == initial["borrow_id"]
    assert repeated["artifacts"] == result["artifacts"] == restarted.query("read")["artifacts"]
    assert transport.counts == calls
