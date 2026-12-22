"""An address difference needs two independent evidence decisions before delivery."""

import pytest
from era.hosts import fact_review


@pytest.mark.parametrize("negative", ["fa", "verifier", "none"])
def test_scoped_alignment_requires_independent_grounding(monkeypatch, negative):
    calls = []

    def invoke(network, key, task, oid, system, role, payload, props):
        assert payload["requested"] == task["situation"]
        assert payload["claims"][0]["relation"] == "parcel to dispatch date"
        assert payload["claims"][0]["value"] == "Monday"
        assert "decision" not in str(payload)
        calls.append(role)
        if role == negative:
            return dict(decision="missing", issue="relation", quote="The parcel")
        return dict(decision="supported", issue="none", quote="The parcel was dispatched on Monday.")

    monkeypatch.setattr(fact_review, "_call", invoke)
    claim = dict(statement="The parcel was dispatched on Monday.", value="Monday", goal="identify dispatch date", relation="parcel to dispatch date")
    task = dict(envelope=dict(text="When was the parcel dispatched?"), situation=dict(goal="identify date", relation="parcel to date"))
    result = fact_review.check(None, "k", task, "id", [dict(claim=claim, quote=claim["statement"], requires_alignment=True)], "", "")
    assert set(calls) == {"fa", "verifier"} and len(calls) == 2
    assert (result["decision"] == "supported") == (negative == "none")
    assert set(result["alignment"]) == {"fa", "verifier"}
