"""Preview, scope and integrity of owner-approved address revisions."""

import json

import pytest

from era.experience.channel_upgrade import preview, project


def _card(name, constraint=None, deps=None):
    raw = {
        "schema": "beacon-v1",
        "address": {"goal": "send", "relation": "sender recipient", "constraints": [constraint] if constraint else []},
        "pre": [],
        "post": [{"id": "sent", "fact": "delivered", "op": "eq", "value": True}],
        "dependencies": deps or [],
        "coverage": [],
    }
    return dict(id=name, version=1, body="How to send a report", class_key="report", env="", beacon_json=json.dumps(raw))


def _decision():
    return dict(id="first", version=1, constraint="via relay", channel="relay", mode="required")


def test_empty_state_and_owner_selection():
    assert not preview({}, [], {})["changes"]
    dep = {"artifact_id": "ref", "version": 1}
    rows = {"first": _card("first", "via relay", [dep]), "ref": _card("ref")}
    assert len(preview(rows, [], {})["pending"]) == 1
    plan = preview(rows, [_decision()], {})
    assert not plan["pending"]
    result = project(rows["first"], plan["changes"]["first"])
    assert result["dependencies"] == [dep] and result["address"]["constraints"] == ["channel:v1:required:relay"]
    assert plan["comparison"]["first"]["typed_after"] == ["first"]
    assert plan["comparison"]["first"]["typed_before"] == []
    assert "channel" not in rows["first"]["beacon_json"]
    assert not preview(rows, [], plan["changes"])["changes"]
    with pytest.raises(ValueError):
        project(dict(rows["first"], version=2), plan["changes"]["first"])


@pytest.mark.parametrize("bad", [dict(id="other"), dict(version=2), dict(mode="allowed"), dict(channel="other"), dict(constraint="via")])
def test_owner_cannot_relabel_wrong_source_or_guess_names(bad):
    with pytest.raises(ValueError):
        preview({"first": _card("first", "via relay")}, [{**_decision(), **bad}], {})


def test_conflicting_evidence_does_not_choose_for_owner():
    records = {"first": _card("first", "via relay")}
    for mode in ("required", "forbidden"):
        records[mode] = _card(mode, dict(constraint="via relay", channel="relay", mode=mode))
    ambiguous = preview(records, [], {})
    assert not ambiguous["changes"] and len(ambiguous["pending"]) == 1
    del records["forbidden"]
    assert preview(records, [], {})["changes"]["first"]["version"] == 1
