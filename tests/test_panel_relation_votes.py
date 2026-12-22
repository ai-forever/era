"""Relation identities and vote counts must be stable on panel replay."""

import pytest

from era.experience.beacon_relations import _panel_relations


def vote(judge):
    return {"judge": judge, "relations": [{"target_id": "b", "target_version": 1, "relation": "alternative", "scope": [], "evidence": {"reason": judge}}]}


def test_same_judge_cannot_increase_relation_support():
    candidate = {"id": "a", "version": 1}
    panel = [vote("strict"), vote("context"), vote("strict")]
    rows = list(_panel_relations(candidate, panel))
    assert rows == list(_panel_relations(candidate, panel[::-1]))
    assert len(rows) == 1
    assert set(rows[0][2]) == {"strict", "context"}


@pytest.mark.parametrize("key,value", [("scope", {}), ("target_version", True), ("target_id", []), ("relation", None)])
def test_invalid_relation_is_rejected_before_persistence(key, value):
    verdict = vote("strict")
    verdict["relations"][0][key] = value
    with pytest.raises(ValueError, match="invalid_beacon_relation_proposals"):
        list(_panel_relations({"id": "a", "version": 1}, [verdict]))
