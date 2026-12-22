"""A strict trust decision selects content at its original level and never relaxes the reader's policy."""

from dataclasses import replace
from itertools import permutations

import pytest

from era.core.decision_policy import decision_mode
from era.core.evidence_policy import minimum_evidence, permits
from era.experience.fact_trust import resolve
from era.foundation.runtime_io import digest
from tests.test_fact_trust_calibration import _card, _proof


@pytest.mark.parametrize(
    "reason,cards",
    [
        ("no_records", []),
        ("invalid_record_set", [_card("A"), _card("A")]),
        ("invalid_record_set", [dict(_card("A"), retired=True)]),
        ("invalid_binding", [dict(_card("A"), claim={})]),
        ("unbound", [dict(_card("A"), beacon_json="{}")]),
        ("mixed_scope", [_card("A"), _card("B", subject="Aquila")]),
        ("mixed_scope", [_card("A"), _card("B", period="2032")]),
        ("competing_evidence", [_card("A"), _card("B", "Quito")]),
    ],
)
def test_unresolved_content_has_no_winner_and_keeps_reason(cards, reason):
    with decision_mode("soft"):
        soft = resolve(cards)
    with decision_mode("strict"):
        strict = resolve(cards)
    assert "decision" not in soft
    assert soft["state"] == ("conflict" if reason == "competing_evidence" else "unknown")
    assert strict["decision"] == "no" and strict["state"] == ("conflict" if reason == "competing_evidence" else "rejected")
    assert soft["ids"] == strict["ids"] == []
    assert soft["diagnostics"] == strict["diagnostics"]
    assert strict["diagnostics"]["reason"] == reason
    assert not permits(strict["state"], strict["diagnostics"])


@pytest.mark.parametrize("count", [0, 1, 2])
def test_selection_never_certifies_an_unproven_alternative(count):
    a, b = _card("A"), _card("B", "Quito")
    proofs = tuple(replace(_proof(a, str(i)), observation_sha256=digest(["passage", i])) for i in range(count))
    for cards in permutations([a, b] if count else [a]):
        with decision_mode("soft"):
            soft = resolve(list(cards), owner_evidence=proofs, now=12)
        with decision_mode("strict"):
            strict = resolve(list(cards), owner_evidence=proofs, now=12)
        assert strict == dict(soft, decision="yes")
        assert strict["ids"] == ["A"]
        assert strict["state"] == ("confirmed" if count == 2 else "attributed")
        for i, level in enumerate(("probable", "supported", "confirmed")):
            with minimum_evidence(level):
                assert permits(strict["state"], strict["diagnostics"]) == (count >= i)
