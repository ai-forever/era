"""Two readers can use coordinates without seeing any claims, card IDs or expected thresholds."""

import json

import pytest

from era.core.semantic_fields import build_request
from era.core.situation_fragments import TaskFragments


def _request(text: str, independent: bool = False) -> dict:
    _, data = build_request(TaskFragments(text, "job"), ["declared.number.meter.offset"], independent=independent)
    return json.loads(data)


def test_literal_positions_are_absolute_and_identical_for_both_roles() -> None:
    text = "📐 Проверить показания.\nMeter offset −32.5 (declared.number.meter.offset = −32.5)."
    request = _request(text)
    assert request == _request(text, True)
    positions = request["token_positions"]
    assert all(text[start:end] == token for token, start, end in positions)
    assert [a for token, a, _ in positions if token == "−32.5"] == [text.index("−32.5"), text.rindex("−32.5")]
    assert ["Meter", text.index("Meter"), text.index("Meter") + 5] in positions


@pytest.mark.parametrize("text", ["meter " * 65, "z" * 1025])
def test_large_requests_keep_the_source_without_a_partial_index(text: str) -> None:
    request = _request(text)
    assert "token_positions" not in request
    assert request["fragments"][0]["text"] == text.strip()


def test_original_field_dictionary_is_unchanged() -> None:
    _, request = build_request(TaskFragments("Pay 52.", "job"), ["payment.rub"])
    assert "token_positions" not in json.loads(request)


def test_repeated_subject_index_preserves_both_locations_and_does_not_link_claims() -> None:
    text = "📐 Inspect the meter. The meter offset is 39 mm (declared.number.meter.offset = 39)."
    data = _request(text)
    assert data == _request(text, True)
    first, second = data["fragments"]
    assert data["repeated_owner_tokens"] == {
        "meter": [
            {"span": [text.index("meter"), text.index("meter") + 5], "fragment_id": first["fragment_id"]},
            {"span": [text.index("meter offset"), text.index("meter offset") + 5], "fragment_id": second["fragment_id"]},
        ]
    }
    assert "repeated_owner_tokens" not in _request("The meter offset is 39 (declared.number.meter.offset = 39).")


def test_two_owners_are_not_collapsed_by_the_coordinate_index() -> None:
    from era.core import semantic_decision
    from era.foundation.runtime_io import digest
    from .test_semantic_fields import _reading, _loc

    text = "Inspect the north meter. The south meter offset is 39 mm."
    key = "declared.number.meter.offset"
    f, a = _reading(text, "meter", key, "parameter", "39", 39)
    b = json.loads(json.dumps(a))
    b["entities"][0].update(_loc(f, "meter", last=True))
    assert len(_request(text)["repeated_owner_tokens"]["meter"]) == 2
    record = dict(
        domain="fields",
        fields=[key],
        text=f.task_sha256,
        scope=f.scope_sha256,
        policy=semantic_decision.POLICY,
        fa_request=digest("first"),
        verifier_request=digest("second"),
        integer_fields=[],
        fa=a,
        verifier=b,
    )
    assert semantic_decision.decide(f, record) == ([], {key: "independent_readings_disagree"})
