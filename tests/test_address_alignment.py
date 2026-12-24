"""The verifier grounds the fact independently. Only the final FA gets its objection."""

import pytest
from era.hosts import fact_review


@pytest.mark.parametrize("negative", ["fa", "verifier", "overruled", "none"])
def test_scoped_alignment_requires_independent_grounding(monkeypatch, negative):
    calls = []

    def invoke(network, key, task, oid, system, role, payload, props):
        assert payload["requested"] == task["situation"]
        assert payload["claims"][0]["relation"] == "parcel to dispatch date"
        assert payload["claims"][0]["value"] == "Monday"
        if system.startswith("ERA_FACT_ARBITRATION_V1"):
            assert role == "fa" and calls == ["verifier"]
            assert payload["kernel"] == ["verifier_objection"]
            assert payload["verifier"] == dict(decision="missing", issue="relation", quote="The parcel")
            calls.append(role)
            if negative == "overruled":
                return dict(
                    decision="yes", comparison="equivalent", quote="The parcel was dispatched on Monday.", reason="The literal dispatch date is present."
                )
            return dict(decision="no", comparison="unsupported", quote="", reason="The dispatch relation is not established.")
        assert "decision" not in str(payload)
        calls.append(role)
        if role == negative or (role == "verifier" and negative == "overruled"):
            return dict(decision="missing", issue="relation", quote="The parcel")
        return dict(decision="supported", issue="none", quote="The parcel was dispatched on Monday.")

    monkeypatch.setattr(fact_review, "_call", invoke)
    claim = dict(statement="The parcel was dispatched on Monday.", value="Monday", goal="identify dispatch date", relation="parcel to dispatch date")
    task = dict(envelope=dict(text="When was the parcel dispatched?"), situation=dict(goal="identify date", relation="parcel to date"))
    result = fact_review.check(None, "k", task, "id", [dict(claim=claim, quote=claim["statement"], requires_alignment=True)], "", "")
    assert set(calls) == {"fa", "verifier"} and len(calls) == 2
    accepted = negative in ("none", "overruled")
    assert (result["decision"] == "supported") == accepted
    assert result["fact_decision"] == ("yes" if accepted else "no")
    if negative in ("verifier", "overruled"):
        assert result["arbitration"]["verifier"]["decision"] == "missing"
        assert result["arbitration"]["fa"] == result["fact_decision"]
    else:
        assert set(result["alignment"]) == {"fa", "verifier"}
