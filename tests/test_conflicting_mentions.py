"""Only a fresh observation can resolve conflicting batch mentions."""

from __future__ import annotations

import pytest

from era.core import batch_policy as policy
from era.core.semantic_decision import POLICY as READING
from era.hosts.autonomy_core import POLICY as HOST


@pytest.mark.parametrize("alias", sorted(policy.SERIALS))
@pytest.mark.parametrize("dispute", [{"0042"}, {"*"}])
@pytest.mark.parametrize("source,observed,allowed", [(READING, 6, False), (HOST, 4, False), (HOST, 5, False), (HOST, 6, True)])
def test_positive_claim_requires_new_status(alias, dispute, source, observed, allowed):
    proof = dict(adapter_policy=source, observed_at=observed, receipt=dict(event_id="state"))
    situation = dict(facts={alias: "0042", "batch.status": "active"}, fact_evidence={"batch.status": proof})
    entry = dict(fact="batch.status", batch_owner="0042", value="active", observed_at=observed, event_id="state")
    reason = policy.restriction(situation, dispute, [entry], disputed_at=5)
    assert reason == (None if allowed else "cancelled_status_not_resolved")


def test_uncertain_ref_does_not_poison_a_separate_batch():
    proof = dict(adapter_policy=READING, observed_at=5, receipt=dict(event_id="state"))
    situation = dict(facts={"batch.id": "0043", "batch.status": "active"}, fact_evidence={"batch.status": proof})
    entry = dict(fact="batch.status", batch_owner="0043", value="active", observed_at=5, event_id="state")
    assert policy.restriction(situation, {"0042"}, [entry]) is None
    assert policy.restriction(situation, {"*"}, [entry]) == "cancelled_status_not_resolved"
    assert policy.restriction(situation, set(), [entry], invalid=True) == "batch_status_unverified"
