"""A refreshed borrow carries only current guidance. The original receipt stays immutable."""

import json
import time

import pytest

from era.experience import borrows
from . import test_beta_owner_deadlines as owner_lab

profile = owner_lab.profile
pytestmark = owner_lab.pytestmark


@pytest.mark.parametrize("decision", ["covered", "uncovered", "declined"])
def test_choice_replaces_guidance_and_preserves_receipts(profile, monkeypatch, decision):
    create, _, transport = profile
    owner = create().owner
    deadline = time.time() + 540
    complete = transport.complete

    def with_receipt_requirement(request, **kwargs):
        response = complete(request, **kwargs)
        message = response["choices"][0]["message"]
        data = json.loads(message["content"])
        if "beacon" in data and decision == "covered":
            data["beacon"]["coverage"] = ["receipt"]
        if "action_fragment_id" in data and "receipt" in request["messages"][1]["content"]:
            data["coverage"] = [{"item": "receipt", "fragment_id": data["action_fragment_id"]}]
        message["content"] = json.dumps(data)
        return response

    monkeypatch.setattr(transport, "complete", with_receipt_requirement)
    owner_lab._seed(owner, transport, deadline, ["method-a"])
    owner_lab._open(owner, "read", deadline, "Prepare an audit with a receipt.")
    initial = owner.query("read")
    bid = initial["borrow_id"]
    original = borrows.delivery_receipt(bid)
    assert not initial["artifacts"] and initial["missing_actions"]
    assert initial["partial_instruction"] and initial["missing_coverage"] == ["receipt"]
    assert initial["ready_to_execute"] is False
    prompt = initial["clarification"]
    choice = prompt["decline_choice_id"] if decision == "declined" else prompt["choices"][0]["choice_id"]
    answer = dict(clarification_id=prompt["clarification_id"], choice_id=choice)
    calls = transport.counts
    updated = owner.clarify_address("read", **answer)
    trace = updated["selection_trace"]
    assert updated["revision"] == 1 and updated["borrow_id"] == bid
    assert not updated["clarification"]
    assert updated.get("missing_actions", []) == trace.get("missing_actions", [])
    assert updated.get("missing_coverage", []) == trace["missing_coverage"]
    if decision == "declined":
        assert not updated["artifacts"] and updated["missing_actions"]
        assert updated["action_resolution"] == "no_eligible_confirmed_address"
    else:
        assert len(updated["artifacts"]) == 1 and "missing_actions" not in updated
        assert "action_resolution" not in updated
    if decision == "covered":
        assert trace["complete_for_known_graph"]
        assert {"partial_instruction", "missing_coverage"}.isdisjoint(updated)
        assert updated["ready_to_execute"] is True
    else:
        assert not trace["complete_for_known_graph"]
        assert updated["partial_instruction"] and updated["missing_coverage"] == ["receipt"]
        assert updated["ready_to_execute"] is False

    owner = create().owner
    assert owner.clarify_address("read", **answer) == updated
    assert transport.counts == calls
    assert borrows.delivery_receipt(bid) == original
    (revision,) = borrows.delivery_history(bid)
    assert revision["previous_sha256"] == original["payload_sha256"]
    assert revision["payload"]["artifacts"] == updated["artifacts"]
