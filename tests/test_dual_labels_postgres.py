"""Two independent role readings, real PostgreSQL publication, borrowing and replay."""

from __future__ import annotations

import json
import time

import pytest

from era.experience import borrows, memory
from era.foundation.runtime_io import digest
from era.models.model_role_transport import active_role
from tests import test_network_receipt_recovery as lab

profile = lab.profile
pytestmark = lab.pytestmark

QUESTION = "Which team owns the open request?"
GOAL = "identify request owner"
RELATION = "request to owner"
BODY = "Check the current assignment in the internal routing ledger and confirm the owning team."


def _readers(model, monkeypatch, uncertain):
    """Replace only the fixture transport. No lookup, policy or receipt is mocked."""
    complete = model.complete
    readings, reviews = [], []

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        role = active_role.get()
        if "[READ PARAPHRASE]" in system or "[REFERENCE TARGET]" in system:
            assert is_active() and time.time() < deadline
            model.counts += 1
            prompt = json.loads(user)
            if "[READ PARAPHRASE]" in system:
                assert prompt["proposal_sha256"] == digest(prompt["payload"])
                assert prompt["payload"]["readings"] == sorted(checksum for _, checksum in readings)
                assert "internal routing ledger" not in user
                reviews.append((role, prompt["proposal_sha256"]))
                answer = dict(proposal_sha256=prompt["proposal_sha256"], verdict="uncertain" if role == uncertain else "equivalent")
            else:
                # The public catalogue fallback has no named application here.
                answer = dict(decision="abstain", name="", fragment_id="", action_fragment_id=prompt["action_fragment_id"])
            return dict(
                choices=[dict(message=dict(role="assistant", content=json.dumps(answer)), finish_reason="stop")],
                usage=dict(prompt_tokens=30, completion_tokens=25),
                _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
            )

        response = complete(request, deadline=deadline, is_active=is_active)
        if "[ТИПИЗАЦИЯ]" in system or "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" in system:
            message = response["choices"][0]["message"]
            answer = json.loads(message["content"])
            if "[ТИПИЗАЦИЯ]" in system:
                answer["beacon"]["address"].update(goal=GOAL, relation=RELATION)
            else:
                assert "internal routing ledger" not in user
                answer.update(goal=GOAL if role == "fa" else "determine request owner", relation=RELATION)
                readings.append((role, digest(answer)))
            message["content"] = json.dumps(answer)
        return response

    monkeypatch.setattr(model, "complete", respond)
    return readings, reviews


@pytest.mark.parametrize("uncertain", [None, "verifier"], ids=["both-confirm", "one-uncertain"])
def test_dual_paraphrase_borrow_replay_and_revocation(profile, monkeypatch, uncertain):
    create, _, model = profile
    model.seed = ("ownership", GOAL, [], [], "")
    readings, reviews = _readers(model, monkeypatch, uncertain)
    owner = create().owner
    deadline = time.time() + 540
    owner.open_task("seed", "Find the team currently assigned to a request.", deadline=deadline, class_hint="dispatch")
    assert not owner.query("seed")["artifacts"]
    written = owner.submit_report(
        "seed", outcome="success", result="Confirmed the current assignment.", journal="Checked the active assignment.", experience_candidates=[BODY]
    )
    (ref,) = written["publication_receipt"]["accepted_versions"]
    assert memory.artifact_view(ref["id"])["body"] == BODY
    owner.open_task("read", QUESTION, deadline=deadline, class_hint="dispatch")
    first = owner.query("read")
    bid = first["borrow_id"]
    receipt = borrows.delivery_receipt(bid)
    assert [role for role, _ in readings] == ["fa", "verifier"]
    assert [role for role, _ in reviews] == ["fa", "verifier"] and reviews[0][1] == reviews[1][1]
    if uncertain:
        assert not first["artifacts"] and not first.get("advisories") and not first.get("ready_to_execute")
        assert first["availability"]["error_code"] == "independent_readings_disagree"
        assert first["availability"]["disagreement_fields"] == ["goal"]
        assert receipt["request"]["eligible_versions"] == {}
    else:
        situation = receipt["request"]["situation"]
        assert (situation["goal"], situation["relation"], situation["constraints"]) == (GOAL, RELATION, [])
        assert situation["allow_fallback"] is False
        review = situation["encoding_evidence"]["review"]
        assert all(review[role] == checksum for role, checksum in readings)
        assert review["alignment"]["method"] == "dual_paraphrase"
        assert review["alignment"]["proposal_sha256"] == reviews[0][1]
        (card,) = first["artifacts"]
        assert (card["id"], card["version"], card["body"]) == (ref["id"], ref["version"], BODY)

    calls = model.counts
    reopened = create().owner
    replay = reopened.query("read")
    assert replay["borrow_id"] == bid and replay["artifacts"] == first["artifacts"]
    assert replay.get("availability") == first.get("availability") and model.counts == calls
    if not uncertain:
        assert memory.revoke(ref["id"], "Withdraw the owner lookup procedure")["revoked"]
        for restart in (False, True):
            if restart:
                reopened = create().owner
            stale = reopened.query("read")
            assert stale["borrow_id"] == bid and stale["historical"] and not stale["artifacts"]
            assert borrows.delivery_receipt(bid) == receipt and model.counts == calls
