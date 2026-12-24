"""Two independent role readings, real PostgreSQL publication, borrowing and replay."""

from __future__ import annotations

import json
import time

import pytest

from era.experience import borrows, memory
from era.foundation.runtime_io import digest
from era.models.codex_schema import check_local
from era.models.model_role_transport import active_role
from tests import test_network_receipt_recovery as lab

profile = lab.profile
pytestmark = lab.pytestmark

QUESTION = "Which team owns the open request?"
GOAL = "identify request owner"
RELATION = "request to owner"
BODY = "Check the current assignment in the internal routing ledger and confirm the owning team."


class FinalRead:
    """Local transport for the final FA call. The owner performs all checks and lookup."""

    def __init__(self, model):
        self.model = model
        self.readers = []
        self.decisions = []

    def record(self, reading):
        self.readers.append((active_role.get(), reading))

    def respond(self, request, decision, *, deadline, is_active, question=""):
        assert is_active() and time.time() < deadline
        role = active_role.get()
        assert role == "fa"
        self.model.counts += 1
        prompt = json.loads(request["messages"][1]["content"])
        data = prompt["payload"]
        assert prompt["proposal_sha256"] == digest(data)
        assert data["kind"] == "situation" and data["policy"] == "bastion-read-arbitration-v1"
        assert [role for role, _ in self.readers[-2:]] == ["fa", "verifier"]
        for reader, reading in self.readers[-2:]:
            assert reading == data[reader] and reading["basis"]
        answer = dict(
            proposal_sha256=prompt["proposal_sha256"],
            decision=decision,
            question=question,
            basis="Compared both interpretations with the original task and its constraints.",
        )
        fmt = request["response_format"]["json_schema"]
        assert fmt["name"] == "era_fa_read_arbitration_v1"
        check_local(answer, fmt["schema"])
        self.decisions.append((data, answer))
        return dict(
            choices=[dict(message=dict(role="assistant", content=json.dumps(answer)), finish_reason="stop")],
            usage=dict(prompt_tokens=30, completion_tokens=25),
            _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
        )

    def assert_blocked(self, receipt):
        data, answer = self.decisions[-1]
        status = receipt["payload"]["availability"]
        assert status["status"] == "unavailable" and status["stage"] == "situation_encoding"
        assert status["error_code"] == "independent_readings_disagree" and status["automatic_retry"] is False
        assert status["disagreement_fields"] == data["disagreement_fields"]
        assert status["response_sha256"] == digest([digest(data), answer])
        assert "catalog_evidence" not in status and receipt["request"]["eligible_versions"] == {}
        assert not receipt["payload"]["artifacts"] and not receipt["payload"].get("advisories")

    def assert_bound(self, situation):
        data, answer = self.decisions[-1]
        review = situation["encoding_evidence"]["review"]
        assert situation["allow_fallback"] is False
        assert "alignment" not in review and "source_review" not in review
        for role in ("fa", "verifier"):
            projected = {k: v for k, v in data[role].items() if k not in ("basis", "question", "disposition")}
            assert review[role] == digest(projected)
        record = review["arbitration"]
        assert record["reviews"] == [digest(data[role]) for role in ("fa", "verifier")]
        assert record["decision"] == answer["decision"]
        assert record["fields"] == data["disagreement_fields"]
        assert record["proposal_sha256"] == digest(data)
        assert record["response_sha256"] == digest([digest(data), answer])


def _readers(model, monkeypatch, decision):
    complete = model.complete
    audit = FinalRead(model)

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        role = active_role.get()
        if "[BASTION FINAL READ]" in system:
            assert "internal routing ledger" not in user
            return audit.respond(request, decision, deadline=deadline, is_active=is_active)
        response = complete(request, deadline=deadline, is_active=is_active)
        if "[ТИПИЗАЦИЯ]" in system or "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" in system:
            message = response["choices"][0]["message"]
            answer = json.loads(message["content"])
            if "[ТИПИЗАЦИЯ]" in system:
                answer["beacon"]["address"].update(goal=GOAL, relation=RELATION)
            else:
                assert "internal routing ledger" not in user
                answer.update(goal=GOAL if role == "fa" else "determine request owner", relation=RELATION)
                audit.record(answer)
            message["content"] = json.dumps(answer)
        return response

    monkeypatch.setattr(model, "complete", respond)
    return audit


@pytest.mark.parametrize("decision", ["fa", "reject"])
def test_dual_paraphrase_borrow_replay_and_revocation(profile, monkeypatch, decision):
    create, _, model = profile
    model.seed = ("ownership", GOAL, [], [], "")
    audit = _readers(model, monkeypatch, decision)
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
    assert len(audit.readers) == 2
    ((packet, verdict),) = audit.decisions
    assert packet["request"] == QUESTION and packet["disagreement_fields"] == ["goal"]
    assert packet["eligible_readings"] == ["fa", "verifier"]
    assert verdict["decision"] == first["fa_read"] == decision
    if decision == "reject":
        assert first["state"] == "declined" and first["delivery_decision"] == "no"
        assert not first["artifacts"] and not first["advisories"] and not first["ready_to_execute"]
        assert "borrow_id" not in first and not first["automatic_retry"]
        # The private failure receipt stays empty. No public borrow was authorized.
        bid = owner.service.session_task(owner._sid(), "read")["borrow_id"]
        receipt = borrows.delivery_receipt(bid)
        audit.assert_blocked(receipt)
    else:
        bid = first["borrow_id"]
        receipt = borrows.delivery_receipt(bid)
        situation = receipt["request"]["situation"]
        assert (situation["goal"], situation["relation"], situation["constraints"]) == (GOAL, RELATION, [])
        audit.assert_bound(situation)
        (card,) = first["artifacts"]
        assert (card["id"], card["version"], card["body"]) == (ref["id"], ref["version"], BODY)

    calls = model.counts
    reopened = create().owner
    replay = reopened.query("read")
    assert replay.get("borrow_id") == first.get("borrow_id") and replay["artifacts"] == first["artifacts"]
    assert replay["fa_read"] == decision and replay.get("availability") == first.get("availability")
    assert borrows.delivery_receipt(bid) == receipt and model.counts == calls
    if decision == "reject":
        assert replay == first and reopened.retry_encoding("read", recovery_id="denied") == first
        assert model.counts == calls
    else:
        assert memory.revoke(ref["id"], "Withdraw the owner lookup procedure")["revoked"]
        for restart in (False, True):
            if restart:
                reopened = create().owner
            stale = reopened.query("read")
            assert stale["borrow_id"] == bid and stale["historical"] and not stale["artifacts"]
            assert borrows.delivery_receipt(bid) == receipt and model.counts == calls
