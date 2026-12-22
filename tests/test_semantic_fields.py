"""Replay typed readings against immutable task fragments without a model or database."""

from __future__ import annotations

import json

import pytest

from era.core.semantic_fields import build_request, eligible_fields, project, response_format
from era.core.situation_fragments import TaskFragments
from era.foundation.semantic_protocol import SCHEMA


def _loc(f: TaskFragments, phrase: str, *, last: bool = False) -> dict:
    start = f.task_text.rindex(phrase) if last else f.task_text.index(phrase)
    end = start + len(phrase)
    for row in f.items:
        span = f.resolve(row["fragment_id"])
        if span["start"] <= start < end <= span["end"]:
            return {"fragment_id": row["fragment_id"], "span": [start, end]}
    raise AssertionError("invalid test location")


def _reading(text: str, subject: str, field: str, role: str, phrase: str, value: object, **changes: object) -> tuple[TaskFragments, dict]:
    f = TaskFragments(text, "job")
    owner = {"id": "object", **_loc(f, subject)}
    claim = {
        "id": "c1",
        "entity": owner["id"],
        "field": field,
        "role": role,
        "value": value,
        "mode": "asserted",
        "time": "current",
        "replaces": [],
        "evidence": None,
        **_loc(f, phrase),
        **changes,
    }
    return f, {"schema": SCHEMA, "coverage": [r["fragment_id"] for r in f.items], "entities": [owner], "claims": [claim]}


def test_order_region_is_a_literal_parameter_only() -> None:
    fields = eligible_fields(["region", "order.region", "host.region", "file.exists", "api.reachable"])
    assert fields == ["order.region", "region"]
    f, reading = _reading("The region is East.", "region", "order.region", "parameter", "East", "East")
    assert project(f, ["order.region"], reading)["order.region"]["value"] == "East"
    with pytest.raises(ValueError, match="semantic_field_mismatch"):
        project(f, ["region"], reading)
    reading["claims"][0]["value"] = "West"
    with pytest.raises(ValueError, match="semantic_literal_mismatch"):
        project(f, ["order.region"], reading)


def test_blind_inputs_and_closed_schema() -> None:
    f = TaskFragments("📌 Сумма 81. Склад «Север».", "example")
    fields = ["stand", "order.amount", "stand", "permit.granted", "route.destination"]
    first, user = build_request(f, fields)
    other, independent = build_request(f, fields[::-1], independent=True)
    assert first != other and independent == user
    data = json.loads(user)
    assert set(data) == {"dictionary", "fragments", "fields"}
    assert [row["field"] for row in data["fields"]] == sorted(set(fields))
    for definition in data["fields"]:
        assert set(definition) == {"field", "role", "type", "meaning"}
    for row in data["fragments"]:
        assert f.task_text[row["start"] : row["end"]] == row["text"]
    schema = response_format()["json_schema"]
    assert schema["strict"] and not schema["schema"]["additionalProperties"]
    assert not schema["schema"]["properties"]["claims"]["items"]["additionalProperties"]
    with pytest.raises(ValueError):
        build_request(f, [{"fact": "stand", "op": "eq", "value": "A"}])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        build_request(TaskFragments("Fee. " * 129, "long"), fields)


@pytest.mark.parametrize(
    "key",
    ["file.exists", "connected.db", "report.available", "unknown", "api.reachable", "host", "batch.serial", "batch", "shipment.approved_serial"],
)
def test_host_batch_and_unknown_fields_are_closed(key: str) -> None:
    assert eligible_fields([key, "amount", "archive.available"]) == ["amount", "archive.available"]
    f, out = _reading("Access to the archive has been granted.", "archive", key, "possession", "granted", True)
    with pytest.raises(ValueError, match="semantic_field_mismatch"):
        project(f, [key], out)


@pytest.mark.parametrize(
    "text,subject,field,role,literal,value",
    [
        ("📌 Доступ к архиву предоставлен.", "архиву", "archive.available", "possession", "предоставлен", True),
        ("Permission to publish granted.", "publish", "permit.granted", "permission", "granted", True),
        ("Machine code Ab-01/03.", "Machine", "machine", "identifier", "Ab-01/03", "Ab-01/03"),
        ("Customer number 000099999999999999999.", "Customer", "customer.id", "identifier", "000099999999999999999", "000099999999999999999"),
        ("Цвет синий.", "Цвет", "color", "parameter", "синий", "синий"),
        ("Number of items 19.", "items", "count", "parameter", "19", 19),
        ("Перенеси на стенд В.", "Перенеси", "stand", "destination", "В", "В"),
    ],
)
def test_source_witnesses(text: str, subject: str, field: str, role: str, literal: str, value: object) -> None:
    f, out = _reading(text, subject, field, role, literal, value)
    item = project(f, [field], out)[field]
    assert item["value"] == value and item["role"] == role and item["subject"] == subject
    assert text[item["start"] : item["end"]] == literal
    assert text[item["subject_start"] : item["subject_end"]] == subject
    with pytest.raises(ValueError):
        project(TaskFragments(text, "different scope"), [field], out)


@pytest.mark.parametrize(
    "time,mode",
    [
        ("past", "asserted"),
        ("future", "asserted"),
        ("unknown", "asserted"),
        ("current", "conditional"),
        ("current", "requested"),
        ("current", "denied"),
        ("current", "unknown"),
        ("current", "revoked"),
    ],
)
def test_only_current_assertions_can_grant(time: str, mode: str) -> None:
    f, out = _reading("Permission granted.", "Permission", "permit.granted", "permission", "granted", True, time=time, mode=mode)
    assert project(f, ["permit.granted"], out) == {}


@pytest.mark.parametrize(
    "expression,value,unit",
    [
        ("+94", 94, None),
        ("−₽83 RUB", -83, "rub"),
        ("(83.00 USD)", -83, "usd"),
        ("8 000,95 рублей", 8000.95, "rub"),
        ("−8,3 млн рублей", -8300000, "rub"),
        ("0.83 million USD", 830000, "usd"),
        ("€1,283.25", 1283.25, "eur"),
        ("94 рубля 07 копеек", 94.07, "rub"),
        ("75 euro cents", 0.75, "eur"),
        ("9007199254740993", 9007199254740993, None),
    ],
)
def test_exact_numeric_literals(expression: str, value: int | float, unit: str | None) -> None:
    field = "order.amount" if not unit else "order.amount." + unit
    f, out = _reading(f"💰 Amount: {expression}.", "Amount", field, "amount", expression, value)
    row = project(f, [field], out)[field]
    assert row["value"] == value and row.get("currency") == unit
    for wrong in (-value, value + 1, True, str(value), float("inf")):
        out["claims"][0]["value"] = wrong
        with pytest.raises(ValueError):
            project(f, [field], out)


@pytest.mark.parametrize(
    "literal,exact,wrong",
    [
        ("$2,680", 2680, 2.68),
        ("$2,860", 2860, 2.86),
        ("$1,234.56", 1234.56, 123456),
        ("−$7,008.50", -7008.5, 7008.5),
        ("$0.12", 0.12, 12),
        ("$12,345,678.01", 12345678.01, 12345678),
        ("$9,007,199,254,740,993", 9007199254740993, 9007199254740992.0),
    ],
)
def test_dollar_prefix_selects_exact_grouping(literal: str, exact: int | float, wrong: int | float) -> None:
    f, out = _reading(f"Amount: {literal}.", "Amount", "amount", "amount", literal, exact)
    row = project(f, ["amount"], out)["amount"]
    assert row["value"] == exact and row["currency"] == "usd"
    out["claims"][0]["value"] = wrong
    with pytest.raises(ValueError):
        project(f, ["amount"], out)


@pytest.mark.parametrize(
    "literal,values",
    [
        ("$0,123", [123, 0.123]),
        ("$12,34", [1234, 12.34]),
        ("$02,345", [2345, 2.345]),
        ("$1,23,456", [123456]),
        ("$1,234.567", [1234.567, 1234.57]),
        ("$2.680,50", [2680.5]),
        ("$2.680", [2680, 2.68]),
        ("2,680", [2680, 2.68]),
        ("2,680 USD", [2680, 2.68]),
        ("€2,680", [2680, 2.68]),
    ],
)
def test_never_guess_a_grouping_or_round_to_cents(literal: str, values: list[int | float]) -> None:
    for candidate in values:
        f, out = _reading(f"Amount: {literal}.", "Amount", "amount", "amount", literal, candidate)
        with pytest.raises(ValueError):
            project(f, ["amount"], out)


@pytest.mark.parametrize(
    "text,fragment,evidence",
    [("Amount −\n83 USD.", "83 USD", "−"), ("Amount 83 USD. Sign negative.", "83 USD", "negative"), ("Amount со знаком минус, 83.", "83", "минус")],
)
def test_separate_sign_is_cited_and_checked(text: str, fragment: str, evidence: str) -> None:
    f, out = _reading(text, "Amount", "amount", "amount", fragment, -83)
    out["claims"][0]["evidence"] = _loc(f, evidence)
    assert project(f, ["amount"], out)["amount"]["value"] == -83
    out["claims"][0]["value"] = 83
    with pytest.raises(ValueError):
        project(f, ["amount"], out)


@pytest.mark.parametrize(
    "text,literal,value",
    [
        ("−83 USD", "83 USD", 83),
        ("83 000 USD", "83", 83),
        ("83.000 USD", "83.000 USD", 83),
        ("83 USD", "83", 83),
        ("83 EUR", "83 EUR", 83),
        ("83 USD + 5", "83 USD", 83),
        ("83 USD or less", "83 USD", -83),
        ("83 USD", "83 USD", 83.00001),
        ("83–97 USD", "97 USD", -97),
        ("83 USD", "83 USD", True),
        ("$83 EUR", "$83 EUR", 83),
        ("9007199254740993 USD", "9007199254740993 USD", 9007199254740992.0),
    ],
)
def test_incomplete_or_forged_amounts(text: str, literal: str, value: object) -> None:
    f, out = _reading("Amount: " + text, "Amount", "amount.usd", "amount", literal, value)
    with pytest.raises(ValueError):
        project(f, ["amount.usd"], out)


def test_direction_role_and_assignment_integrity() -> None:
    f, out = _reading("Transfer from Bern to Prague.", "Transfer", "route.origin", "origin", "Bern", "Bern")
    old = out["claims"][0]
    dest = {**old, "id": "c2", "field": "route.destination", "role": "destination", **_loc(f, "Prague"), "value": "Prague"}
    out["claims"].append(dest)
    fields = ["route.origin", "route.destination"]
    assert {k: v["value"] for k, v in project(f, fields, out).items()} == {"route.origin": "Bern", "route.destination": "Prague"}
    dest.update(role="origin")
    with pytest.raises(ValueError):
        project(f, fields, out)
    dest.update(role="destination", value="Bern", **_loc(f, "Bern"))
    with pytest.raises(ValueError):
        project(f, fields, out)


@pytest.mark.parametrize("text,quote,value", [("75 kg", "75", 75), ("— 75", "— 75", -75), ("75%", "75", 75), ("75 ± 1", "75", 75)])
def test_unknown_units_or_ambiguous_signs(text: str, quote: str, value: int) -> None:
    f, out = _reading("Amount: " + text, "Amount", "amount", "amount", quote, value)
    with pytest.raises(ValueError):
        project(f, ["amount"], out)


@pytest.mark.parametrize("unit,accepted", [("USD", True), ("EUR", False)])
def test_related_fields_must_have_one_currency(unit: str, accepted: bool) -> None:
    f, out = _reading(f"Payment 73 USD. Currency {unit}.", "Payment", "payment.amount", "amount", "73 USD", 73)
    second = {**out["claims"][0], "id": "c2", "field": "payment.currency", "role": "parameter", "value": unit, **_loc(f, unit, last=True)}
    out["claims"].append(second)
    result = project(f, ["payment.amount", "payment.currency"], out)
    assert set(result) == ({"payment.amount", "payment.currency"} if accepted else set())


def test_one_serial_cannot_belong_to_two_owner_types() -> None:
    f, out = _reading("Machine 0009.", "Machine", "machine.code", "identifier", "0009", "0009")
    out["claims"].append({**out["claims"][0], "id": "c2", "field": "invoice.number"})
    with pytest.raises(ValueError):
        project(f, ["machine.code", "invoice.number"], out)


def test_revision_chain_and_later_withdrawal() -> None:
    f, out = _reading("Machine A17. Changed to K77. Withdrawn.", "Machine", "machine.code", "identifier", "A17", "A17")
    first = out["claims"][0]
    second = {**first, "id": "c2", "value": "K77", **_loc(f, "K77")}
    out["claims"].insert(0, second)
    assert project(f, ["machine.code"], out) == {}
    second.update(replaces=["c1"], evidence=_loc(f, "Changed"))
    assert project(f, ["machine.code"], out)["machine.code"]["value"] == "K77"
    third = {**second, "id": "c3", "mode": "revoked", "replaces": ["c2"], "evidence": _loc(f, "Withdrawn")}
    out["claims"].append(third)
    assert project(f, ["machine.code"], out) == {}
    third.update(time="future")
    assert project(f, ["machine.code"], out)["machine.code"]["value"] == "K77"
    first.update(replaces=["c3"], evidence=_loc(f, "Changed"))
    with pytest.raises(ValueError):
        project(f, ["machine.code"], out)


def test_disjoint_owners_and_wrong_replacement() -> None:
    f, out = _reading("Machine T3. Other machine T3.", "Machine", "machine.code", "identifier", "T3", "T3")
    out["entities"].append({"id": "another", **_loc(f, "machine")})
    row = {**out["claims"][0], "entity": "another", "id": "c2", **_loc(f, "T3", last=True)}
    out["claims"].append(row)
    assert project(f, ["machine.code"], out) == {}
    row.update(replaces=["c1"], evidence=_loc(f, "Other"))
    with pytest.raises(ValueError):
        project(f, ["machine.code"], out)


@pytest.mark.parametrize("bad", ["alias", "scope", "partial", "role", "foreign", "extra", "float", "duplicate", "case", "unknown", "coverage", "mutated"])
def test_malformed_graph_rejected_atomically(bad: str) -> None:
    f, out = _reading("Machine XZ-12. Verify.", "Machine", "machine", "identifier", "XZ-12", "XZ-12")
    row = out["claims"][0]
    if bad == "alias":
        row["id"] = "object"
    elif bad == "scope":
        row["fragment_id"] = out["coverage"][-1]
    elif bad == "partial":
        row.update(value="12", **_loc(f, "12"))
    elif bad == "role":
        row["role"] = "origin"
    elif bad == "foreign":
        row["field"] = "order.id"
    elif bad == "extra":
        row["op"] = "eq"
    elif bad == "float":
        row["span"][0] = float(row["span"][0])
    elif bad == "duplicate":
        out["claims"].append(row.copy())
    elif bad == "case":
        row["value"] = "xz-12"
    elif bad == "unknown":
        row["entity"] = "unknown"
    elif bad == "coverage":
        out["coverage"].pop()
    else:
        f.task_text += " Stop."
    with pytest.raises(ValueError):
        project(f, ["machine"], out)
