"""Control evidence for the separate verification of card use."""

from copy import deepcopy
import pytest

from era.experience import practice
from era.core.read_policy import read_policy


@pytest.mark.parametrize("policy", ["dual", "single", "selective"])
def test_correct_evidence_is_only_a_claim_and_bad_attribution_never_reaches_scoring(policy):
    card = dict(id="route", version=3, body="Request a stock count", kind="skill", beacon=dict(pre=[], post=[dict(id="count", fact="stock counted")]))
    card["content_sha256"] = practice.content_hash(card)
    captured = [{"tool": "count", "response": "counted 12 volumes"}, {"tool": "label", "response": "shelf B"}]
    evidence = [dict(ref="journal:1", excerpt="counted 12 volumes")]
    valid = dict(
        artifact_id=card["id"],
        version=3,
        content_sha256=card["content_sha256"],
        applied=True,
        pre_observations=[],
        post_observations=[dict(condition_id="count", status="met", evidence=evidence)],
        evidence=evidence,
        mismatch_step="",
        cause="none",
    )
    with read_policy(policy):
        ((_, decision),) = practice.validate_reports([valid], [card], captured=captured)
        assert decision["verification"] == "claimed"
        for mutation in (
            dict(artifact_id="undelivered"),
            dict(version=2),
            dict(content_sha256="0" * 64),
            dict(evidence=[dict(ref="journal:2", excerpt="counted 12 volumes")]),
            dict(evidence=[dict(ref="journal:1", excerpt="counted 120 volumes")]),
        ):
            with pytest.raises(practice.InvalidApplicationReport):
                practice.validate_reports([dict(deepcopy(valid), **mutation)], [card], captured=captured)
