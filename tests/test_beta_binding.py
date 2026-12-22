"""Compatibility for recorded field names and binding of a standalone method."""

from copy import deepcopy

import pytest

from era.core.semantic_fields import eligible_fields, project
from era.core.situation_schema import SituationEncodingError
from era.experience import beacon
from .test_channel_keys import _agree, _channel, _read
from .test_semantic_fields import _reading


@pytest.mark.parametrize(
    "field,role,phrase,source,value",
    [
        ("shipping.destination", "destination", "destination", "The destination is Lisbon.", "Lisbon"),
        ("routing.policy", "parameter", "policy", "The policy is Gold.", "Gold"),
    ],
)
def test_preserved_instruction_parameter(field, role, phrase, source, value):
    assert eligible_fields([field, "host." + field, "runtime." + field, "file.exists"]) == [field]
    scope, reading = _reading(source, phrase, field, role, value, value)
    assert project(scope, [field], reading)[field]["value"] == value
    with pytest.raises(ValueError, match="semantic_field_mismatch"):
        project(scope, ["route.destination" if role == "destination" else "declared.string.routing.policy"], reading)
    reading["claims"][0]["time"] = "past"
    assert not project(scope, [field], reading)


@pytest.mark.parametrize("lead,method", [("Send the report.", "Use Relay"), ("Отправьте отчёт.", "Используйте Relay")])
def test_legacy_pair_has_one_action_and_one_complete_modifier(lead, method):
    text = lead + " " + method + "."
    a = _read(text, _channel(method, "Relay"))
    b = _read(text, _channel(method, "Relay"), action=1)
    for first, second in [(a, b), (b, a)]:
        result = _agree(text, first, second)
        review = result["encoding_evidence"]["review"]
        assert review["action"]["fragment_id"] == a["action_fragment_id"]
        assert review["fa"] != review["verifier"]
        assert result["constraints"] == ["channel:v1:required:relay"]
        assert beacon.normalize_situation(result) == result
    for field in ("goal", "relation"):
        wrong = deepcopy(b)
        wrong[field] = "change request"
        with pytest.raises(SituationEncodingError):
            _agree(text, a, wrong)
    b["constraint_evidence"][0]["action_fragment_id"] = b["action_fragment_id"]
    with pytest.raises(SituationEncodingError):
        _agree(text, a, b)


def test_separate_delivery_is_not_a_method_modifier():
    for text in ("Send report. Send draft via Relay.", "Check report. Send it. Via Relay."):
        args = _channel("via Relay" if "via" in text else "Via Relay", "Relay")
        with pytest.raises(SituationEncodingError):
            _agree(text, _read(text, args), _read(text, args, action=-1))
