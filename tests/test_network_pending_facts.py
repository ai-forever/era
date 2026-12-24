"""Keep a pending fact alive through ACKs, restarts and explicit neutral replies."""

import pytest

from era.core.decision_policy import decision_mode
from era.hosts import fact_pending
from tests import test_pending_fact_recovery as pend
from tests import test_neutral_write_review as neutral

profile = pend.profile
pytestmark = pend.pytestmark


@pytest.mark.parametrize("mode", ["soft", "bastion"], ids=["legacy-context-cannot-override-owner", "bastion"])
def test_ack_then_late_evidence_survives_restart(profile, monkeypatch, mode):
    with decision_mode(mode):
        net, request, seen, first = pend._pending(profile, monkeypatch)
        assert net.owner.memory_mode == "bastion"
        ack = net.dispatch("client", dict(request, clarification_id=first["clarification_id"]))
        assert ack["fact_states"] == first["fact_states"] and not ack["admitted"]
        assert len(fact_pending.entries(net)) == 1
        restarted = pend.prior.lab._owner(profile[0])
        assert restarted.owner.memory_mode == "bastion" and len(fact_pending.entries(restarted)) == 1
        (receipt,) = pend._register(restarted)
        assert receipt["state"] == "completed" and len(receipt["admitted"]) == 1
        assert [row["verified_origins"] for row in seen] == [0, 1]
        assert not fact_pending.entries(restarted)
        assert pend._register(restarted) == [] and len(seen) == 2


@pytest.mark.parametrize("detail", [True, False])
def test_ack_does_not_consume_first_explicit_unknown(profile, monkeypatch, detail):
    with decision_mode("strict"):
        net, answer, seen = neutral._interview(profile, monkeypatch, detail=detail)
        ack = net.dispatch("client", {k: v for k, v in answer.items() if k != "clarification_answer"})
        assert seen == [False] and len(fact_pending.entries(net)) == 1
        answer = dict(answer, clarification_id=ack["clarification_id"])
        receipt = net.dispatch("client", answer)
        assert seen == [False, True] and len(receipt["admitted"]) == int(detail)
        restarted = pend.prior.lab._owner(profile[0])
        assert restarted.dispatch("client", answer) == receipt
        assert receipt["fa_decisions"][0]["decision"] == ("accept" if detail else "reject")
        assert not fact_pending.entries(restarted) and "clarification_id" not in receipt
        assert seen == [False, True]
