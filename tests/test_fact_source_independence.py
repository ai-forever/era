"""An issuer, a copy and contradictory observations cannot manufacture independent evidence."""

from dataclasses import replace
from itertools import permutations

import pytest

from era.experience import fact_trust
from era.foundation.runtime_io import digest
from tests.test_fact_trust_calibration import _card, _proof


@pytest.mark.parametrize("difference", ["origin", "text", "time", "claim", "version", "expired", "future", "invalid_text", "all"])
def test_same_version_needs_two_distinct_active_origin_observation_pairs(difference):
    card = _card("A")
    first = replace(_proof(card, "a"), observation_sha256=digest("first"))
    other = replace(_proof(card, "b"), observation_sha256=digest("second"))
    second = {
        "origin": replace(other, observation_sha256=first.observation_sha256),
        "text": replace(other, root_sha256=first.root_sha256),
        "time": replace(first, observed_at=11),
        "claim": replace(other, claim_sha256=digest("different claim")),
        "version": replace(other, version=2),
        "expired": replace(other, valid_until=11),
        "future": replace(other, observed_at=13),
        "invalid_text": replace(other, observation_sha256="bad hash"),
        "all": other,
    }[difference]
    for supplied in permutations((first, second)):
        result = fact_trust.resolve([card], owner_evidence=supplied, now=12)
        assert result["state"] == ("confirmed" if difference == "all" else "attributed")
        assert result["ids"] == ["A"]
        assert result["diagnostics"]["independent_roots"] == (2 if difference == "all" else 0 if difference == "origin" else 1)


def test_one_root_cannot_support_both_sides():
    a, b = _card("A"), _card("B", "Quito", report="second source")
    supplied = (_proof(a, "one"), _proof(b, "one"))
    verdict = fact_trust.resolve([a, b], owner_evidence=supplied, now=12)
    assert verdict["state"] == "conflict" and not verdict["ids"]
    assert verdict["diagnostics"]["independent_roots"] == 0
