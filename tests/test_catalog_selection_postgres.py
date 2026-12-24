"""A signed group stays intact through selection, publication, replay, advice and revocation."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from era.experience import catalog_experience, host_steps, memory
from era.foundation.runtime_io import digest
from era.hosts.experience_dialogue import _events
from tests import test_signed_catalog_groups as group

lab = group.lab
profile = lab.profile
pytestmark = lab.pytestmark


def _review(model, monkeypatch, blocked):
    complete = model.complete
    calls = []

    def respond(request, *, deadline, is_active):
        response = complete(request, deadline=deadline, is_active=is_active)
        system, user = [m["content"] for m in request["messages"][:2]]
        if not system.startswith("ERA_EXPERIENCE_INTAKE_V1"):
            return response
        payload = json.loads(user.split("\n\nERA_WORKER_CONTEXT_V1")[0])
        if payload.get("evidence_origin") != "signed_host_catalog":
            return response
        assert payload["round"] == 1 and not payload["previous"] and "correction" not in payload
        assert payload["required_issues"] == [{}, {}, {}, {}]
        message = response["choices"][0]["message"]
        answer = json.loads(message["content"])
        for i, reason in blocked.items():
            answer["items"][i]["goal"] = dict(reason=reason, question="How is this catalogue relevant?")
        message["content"] = json.dumps(answer)
        calls.append(answer)
        return response

    monkeypatch.setattr(model, "complete", respond)
    return calls


@pytest.mark.parametrize(
    ("blocked", "state"),
    [
        ({0: "unclear", 2: "unclear", 3: "unclear"}, "clarification_required"),
        ({0: "negative", 2: "unsupported", 3: "unclear"}, "rejected"),
        ({i: "unclear" for i in range(4)}, "clarification_required"),
    ],
    ids=("middle-only", "negative-sibling", "none-clear"),
)
def test_signed_group_keeps_only_rows_with_explicit_fa_support(profile, monkeypatch, blocked, state):
    create, _, model = profile
    network = lab._owner(create)
    catalogs = (*group._CATALOGS, "events.list_events")
    group._type_per_app(model, monkeypatch, catalogs)
    calls = _review(model, monkeypatch, blocked)
    scope, opened, _, first = lab._open(network, "donor", group.disagreement._TASK)
    binding = dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=first["borrow_id"])
    capture = group._capture(network, opened, binding, catalogs)
    blank = dict(context_id=opened["experience_request"]["context_id"], items=[])
    request = dict(
        scope, action="report", operation="partial-batch", outcome="failure", result="Incomplete", journal="Private attempt.", positive_experience=blank
    )
    pending = network.dispatch("client", request)
    assert pending["state"] == "clarification_required"
    request["clarification_id"] = pending["clarification_id"]
    receipt = network.dispatch("client", request)
    assert receipt["state"] == "completed" and receipt["report_accepted"] is True
    assert len(calls) == 1
    count = model.counts
    assert network.dispatch("client", request) == receipt
    network = lab._owner(create)
    assert network.dispatch("client", request) == receipt
    assert model.counts == count and len(calls) == 1

    key = opened["observation_scope"]["task_key"]
    native = network.owner.service.session_task(network.sid, key)
    logged = _events(network.owner, key, "experience_review")[-1]
    assert logged["draft"]["positive_experience"] == blank and logged["review"]["state"] == "declined"
    record = logged["catalog"]
    assert native[host_steps.EVENT] == capture and record["capture_sha256"] == digest(capture)
    assert record["items"] == catalog_experience.items(native) and len(record["items"]) == 4
    review = record["review"]
    assert review["state"] == state and review["catalog_decision_v2"] == calls[0]
    assert [q["item"] for q in review["questions"]] == sorted(blocked)
    selected, bodies = catalog_experience.approved_selection(native, logged["draft"], record)
    assert bodies == native["report"]["experience_candidates"]
    damaged = deepcopy(record)
    damaged["items"].pop(0)
    with pytest.raises(ValueError, match="catalog_evidence_mismatch"):
        catalog_experience.approved(native, logged["draft"], damaged)

    if len(blocked) == 4:
        assert selected == bodies == receipt["candidates"] == receipt["admitted"] == []
        return
    assert selected == [record["items"][1]]
    (candidate,) = receipt["candidates"]
    (ref,) = receipt["admitted"]
    assert ref == dict(id=candidate["id"], version=candidate["version"])
    assert candidate["decision"] == "accepted" and candidate["index"] == 0 and candidate["input_positions"] == [0]
    assert candidate["candidate_sha256"] == digest(bodies[0]) and memory.artifact_view(ref["id"])["body"] == bodies[0]
    item = selected[0]
    assert item["evidence"].endswith(" " + digest(capture["rows"][1]))
    assert "billing.list_invoices" in item["result"] and "billing.show_invoice" in item["result"]
    audit = group.disagreement._readers(model, monkeypatch, "omit-verifier", decision="fa")
    _, _, query, delivery = lab._open(network, "recipient", group.disagreement._TASK)
    assert len(audit.decisions) == 1
    frozen = group._confirmed_catalog_read(delivery, audit, [ref])
    (note,) = delivery["advisories"]
    assert note["mode"] == "advice_only" and note["executable"] is False
    assert dict(id=note["id"], version=note["version"]) == ref
    assert note["body"] == item["result"] + " " + item["limits"]
    assert all(term not in note["body"] for term in ("stock.", "events.", "archive.", "Private attempt"))
    count = model.counts
    assert lab._owner(create).dispatch("client", query) == delivery
    assert memory.revoke(ref["id"], "Withdraw the selected catalogue")["revoked"]
    redelivery = lab._owner(create).dispatch("client", query)
    assert not redelivery["advisories"] and group.disagreement._empty_execution(redelivery) == frozen
    assert len(audit.decisions) == 1
    assert model.counts == count and len(calls) == 1
