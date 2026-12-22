"""Only source-grounded, individually approved and still visible versions match offline."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from era.experience import fact_shadow as shadow
from era.foundation import config
from tests.test_fact_trust_calibration import _card


def _legacy(aid, subject):
    quote = f"{subject} was in Lima 2031."
    card = _card(aid, subject=subject, report=quote)
    meta = json.loads(card["beacon_json"])
    meta.pop("claim")
    card.pop("claim")
    meta["address"] = {"goal": "read notice", "relation": "reports", "constraints": ["public"]}
    card.update(beacon_json=json.dumps(meta), valid_from=10, valid_until=50)
    return card, quote


def _proposal(aid, subject):
    return shadow.Proposal(aid, 1, "identify location", "meeting to location", subject, "Lima", "2031", "positive")


def _test_state():
    material = {"A": _legacy("A", "Orion"), "B": _legacy("B", "Vega")}
    proposals = [_proposal("A", "Orion"), _proposal("B", "Vega")]
    reader = lambda aid, now: material.get(aid)
    approvals = {row["id"]: row["approval_sha256"] for row in shadow.preview(proposals, reader, now=15)}
    return material, reader, proposals, approvals


QUERY = {"goal": "determine location", "relation": "meeting to location", "subject": "Orion", "period": "2031", "constraints": ["public"]}
ORIGINAL = dict(QUERY, goal="read notice", relation="reports")


def test_reproducibility_scope_and_rollback_preserve_originals():
    material, reader, proposals, approvals = _test_state()
    before = deepcopy(material)
    index = shadow.build(proposals, approvals, reader, now=15)
    assert index == shadow.build(proposals[::-1], approvals, reader, now=19)
    assert index.revision != index.original
    assert all(word not in str(index) for word in ("Orion", "Lima", "Vega"))
    assert shadow.compare(index, QUERY, reader, now=22) == {"before": [], "after": ["A"]}
    assert shadow.compare(index, ORIGINAL, reader, now=22) == {"before": ["A", "B"], "after": []}
    for other in (dict(QUERY, subject="Sol"), dict(QUERY, period=""), dict(QUERY, constraints=[])):
        assert shadow.compare(index, other, reader, now=22) == {"before": [], "after": []}
    old = shadow.rollback(index)
    assert old.revision == index.original and old == shadow.rollback(old)
    assert shadow.compare(old, ORIGINAL, reader, now=22) == {"before": ["A", "B"], "after": ["A", "B"]}
    assert shadow.compare(old, QUERY, reader, now=22) == {"before": [], "after": []}
    assert material == before


def test_each_exact_binding_requires_an_explicit_review():
    material, reader, proposals, approvals = _test_state()
    for incorrect in ({}, {"A": approvals["A"]}, {"A": approvals["B"], "B": approvals["A"]}):
        with pytest.raises(ValueError, match="approval_missing_or_stale"):
            shadow.build(proposals, incorrect, reader, now=15)
    with pytest.raises(ValueError, match="approval_missing_or_stale"):
        shadow.build([replace(proposals[0], goal="determine location"), proposals[1]], approvals, reader, now=16)
    with pytest.raises(ValueError, match="unknown_shadow_relation"):
        shadow.preview([replace(proposals[0], goal="different question")], reader, now=16)
    with pytest.raises(ValueError, match="duplicate_shadow_request"):
        shadow.preview([proposals[0]] * 2, reader, now=15)
    with pytest.raises(ValueError, match="unbound_fact_field"):
        shadow.preview([replace(proposals[0], value="Quito")], reader, now=15)
    with pytest.raises(ValueError, match="answer_in_fact_address"):
        shadow.preview([replace(proposals[0], goal="locate Lima")], reader, now=15)
    material["A"][0]["source_task_id"] = "changed owner source"
    with pytest.raises(ValueError, match="approval_missing_or_stale"):
        shadow.build(proposals, approvals, reader, now=15)


@pytest.mark.parametrize("change", ["retired", "hidden", "revoked", "quarantined", "citation", "version", "time", "missing"])
def test_permissions_and_original_journal_rechecked_on_every_comparison(change):
    material, reader, proposals, approvals = _test_state()
    index = shadow.build(proposals, approvals, reader, now=15)
    row, quote = material["A"]
    now = 15
    if change == "retired":
        row["retired"] = True
    elif change == "hidden":
        material.pop("A")
    elif change == "revoked":
        row["status"] = "отозван"
    elif change == "quarantined":
        row["status"] = config.ST_QUARANTINE
    elif change == "version":
        row["version"] += 1
    elif change == "time":
        now = 50
    else:
        material["A"] = (row, "wrong journal" if change == "citation" else "")
    assert shadow.compare(index, QUERY, reader, now=now)["after"] == []
    assert "A" not in shadow.compare(shadow.rollback(index), ORIGINAL, reader, now=now)["after"]
    assert not shadow.preview(proposals[:1], reader, now=now)
    with pytest.raises(ValueError, match="approval_missing_or_stale"):
        shadow.build(proposals, approvals, reader, now=now)


def test_the_cited_excerpt_must_contain_the_statement():
    material, reader, proposals, _ = _test_state()
    row, quote = material["A"]
    row["body"] = row["body"].replace("Lima", "Quito")
    assert not shadow.preview([replace(proposals[0], value="Quito")], reader, now=15)
