"""Numeric task parameters use mathematical equality after exact evidence validation."""

from copy import deepcopy
import json

import pytest

from era.core import card_contract, semantic_decision, semantic_fields
from era.experience import beacon
from .test_extensible_fields import _read
from .test_semantic_fields import _loc, _reading


KEY = "declared.number.sensor.threshold"


@pytest.mark.parametrize("separator", [".", ","])
@pytest.mark.parametrize("sign,multiplier", [("", 1), ("−", -1), ("-", -1)])
@pytest.mark.parametrize("stem,subject", [("Sensor threshold", "Sensor"), ("Датчик порог", "Датчик")])
def test_one_zero_and_three_fractional_digits_are_unambiguous_for_declared_numbers(separator, sign, multiplier, stem, subject):
    literal = f"{sign}0{separator}125"
    value = multiplier * 0.125
    f, a = _reading(f"{stem} {literal}.", subject, KEY, "parameter", literal, value)
    result, _ = _read(f.task_text, [KEY], [a, a], wanted=value)
    assert result["facts"][0]["value"] == value
    a["claims"][0]["value"] = multiplier * 125
    with pytest.raises(ValueError):
        semantic_fields.project(f, [KEY], a)


@pytest.mark.parametrize(
    "key,role,phrase,value",
    [
        ("amount", "amount", "0.125", 0.125),
        ("amount", "amount", "0,125", 125),
        ("score", "parameter", "0.125", 0.125),
        (KEY, "parameter", "1.234", 1.234),
        (KEY, "parameter", "1,234", 1234),
        (KEY, "parameter", "00,125", 0.125),
        (KEY, "parameter", "0.125%", 0.125),
        (KEY, "parameter", "$0.125", 0.125),
        (KEY, "parameter", "0,125 million", 0.125),
        (KEY, "parameter", "9007199254740993", 9007199254740992.0),
        (KEY, "parameter", "100000000000000000000000", 1e23),
    ],
)
def test_notation_is_not_relaxed_for_other_types_units_or_ambiguous_values(key, role, phrase, value):
    f, a = _reading(f"Sensor {phrase}.", "Sensor", key, role, phrase, value)
    with pytest.raises(ValueError):
        semantic_fields.project(f, [key], a)


@pytest.mark.parametrize(
    "op,want,got,expected",
    [
        ("eq", 1, 1.0, "true"),
        ("ne", 1, 1.0, "false"),
        ("eq", 1.0, 1, "true"),
        ("ne", 1.0, 1, "false"),
        ("in", [1, 2.5], 1.0, "true"),
        ("in", [1.0, 2], 1, "true"),
        ("lte", 1.0, 1, "true"),
        ("gte", 1, 1.0, "true"),
        ("eq", -0.0, 0, "true"),
        ("eq", 1, 1.0000000000000002, "false"),
        ("ne", 1, True, "unknown"),
        ("ne", 1, "1", "unknown"),
        ("ne", "1", 1, "unknown"),
        ("ne", True, 1, "unknown"),
        ("exists", True, False, "unknown"),
        ("in", [1, True], 1, "unknown"),
        ("ne", 1, float("inf"), "unknown"),
        ("ne", 1, None, "unknown"),
        ("eq", 2**53 + 1, float(2**53), "false"),
        ("ne", 2**53 + 1, float(2**53), "true"),
        ("gte", 2**53 + 1, float(2**53), "false"),
        ("lte", float(2**53), 2**53 + 1, "false"),
        ("gte", 10**400, 10**400 + 1, "true"),
    ],
)
def test_sdk_and_terminal_share_a_numeric_contract(op, want, got, expected):
    condition = dict(fact=KEY, op=op, value=want)
    assert beacon.evaluate_condition(condition, {KEY: got})["state"] == expected
    assert card_contract.evaluate(condition, {KEY: got}) == expected.upper()


@pytest.mark.parametrize(
    "field,expected,actual",
    [
        ("sensor.threshold", 1.0, 1),
        ("amount", 1.0, 1),
        ("declared.boolean.report.indexed", True, 1),
        ("declared.identifier.order.code", "0042", 42),
        ("declared.string.report.page", "1", 1),
        ("declared.number.host.access", 1, 1.0),
    ],
)
def test_no_equivalence_outside_valid_numeric_fields(field, expected, actual):
    rule = dict(fact=field, op="eq", value=expected)
    assert beacon.evaluate_condition(rule, {field: actual})["state"] == "false"
    assert card_contract.evaluate(rule, {field: actual}) == "FALSE"


@pytest.mark.parametrize("left,right", [(1, 1.0), (1.0, 1), (1.0, 1.0), (0, -0.0), (2**53 + 1, 2**53 + 1)])
def test_two_roles_agree_without_rewriting_receipts(left, right):
    witness = str(int(left))
    f, a = _reading(f"Sensor threshold {witness}.", "Sensor", KEY, "parameter", witness, left)
    b = deepcopy(a)
    b["claims"][0]["value"] = right
    result, _ = _read(f.task_text, [KEY], [a, b], wanted=right)
    saved = json.loads(json.dumps(result))
    (item,) = saved["facts"]
    assert item["value"] == left and type(item["value"]) is type(left)
    assert type(saved["readings"]["fields"]["verifier"]["claims"][0]["value"]) is type(right)
    link = semantic_decision.binding(item["source"], left)
    assert semantic_decision.verify(f, item["source"], left, KEY, saved, link)
    if type(left) is not type(right):
        assert not semantic_decision.verify(f, item["source"], right, KEY, saved, link)


def test_different_occurrences_still_require_agreement():
    f, a = _reading("Sensor 1 or 1.", "Sensor", KEY, "parameter", "1", 1)
    b = deepcopy(a)
    b["claims"][0].update(value=1.0, **_loc(f, "1", last=True))
    result, _ = _read(f.task_text, [KEY], [a, b])
    assert result["facts"] == []
    assert result["decisions"][KEY] == "independent_readings_disagree"


def test_repeated_claim_and_revocation_follow_numeric_identity():
    f, a = _reading("Sensor 1. Confirmed 1.0. Revoked 1.0.", "Sensor", KEY, "parameter", "1", 1)
    second = {**a["claims"][0], "id": "next", "value": 1.0, **_loc(f, "1.0")}
    a["claims"].append(second)
    assert semantic_fields.project(f, [KEY], a)[KEY]["value"] == 1
    second.update(mode="revoked", evidence=_loc(f, "Revoked"), replaces=["c1"], **_loc(f, "1.0", last=True))
    assert semantic_fields.project(f, [KEY], a) == {}


@pytest.mark.parametrize("literal,value", [("28", 28), ("−2.75", -2.75), ("0,125", 0.125)])
@pytest.mark.parametrize("tail", ["", ", proceed.", " now."])
def test_scoped_scalar_annotation_is_not_an_accounting_negative(literal, value, tail):
    f, a = _reading(f"Sensor ({KEY} = {literal}){tail}", "Sensor", KEY, "parameter", literal, value)
    result, _ = _read(f.task_text, [KEY], [a, a], wanted=value)
    assert result["facts"][0]["value"] == value
    source = result["facts"][0]["source"]
    assert semantic_decision.verify(f, source, value, KEY, result, semantic_decision.binding(source, value))


@pytest.mark.parametrize(
    "tail",
    [
        "(28)",
        "28)",
        "(other = 28)",
        f"({KEY} >= 28)",
        f"({KEY} = 28))",
        f"({KEY} = 28)%",
        f"({KEY} = 28) / 2",
        f"({KEY} = 28)2",
        f"({KEY} = 28)ms",
        f"− ({KEY} = 28)",
        f"({KEY} = (28))",
        f"({KEY} = −28)",
    ],
)
def test_incomplete_or_wrong_field_annotation_does_not_authorize_an_unsigned_literal(tail):
    f, row = _reading(f"Sensor {tail}", "Sensor", KEY, "parameter", "28", 28)
    with pytest.raises(ValueError):
        semantic_fields.project(f, [KEY], row)
