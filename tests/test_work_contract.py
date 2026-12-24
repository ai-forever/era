"""V2 tests exercise the production contracts and readers with local model replies."""

from dataclasses import FrozenInstanceError
import json

import pytest

from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import SituationEncodingError
from era.experience import beacon, memory_situation, work_order as orders
from era.experience.beacon_addressing import resolve_address
from era.foundation.runtime_io import canonical, digest


def fields(**changes):
    spec = dict(
        schema="work-order-v2",
        goal="Сверить дневные запасы",
        relation="ведомость в остаток",
        standard="MERGE-2",
        revision=7,
        operator="manual",
        criterion="Return the sum of all matching units.",
        constraints=["Respect the selected warehouse.", "Preserve signs."],
        input_schema={
            "type": "array",
            "minItems": 1,
            "maxItems": 7,
            "items": {
                "type": "object",
                "required": ["location", "qty"],
                "properties": {"location": {"type": "string", "enum": ["col", "num"]}, "qty": {"type": "integer", "minimum": -8, "maximum": 9}},
            },
        },
        output_schema={"type": "integer", "minimum": -56, "maximum": 63},
    )
    return {**spec, **changes}


def contract(**changes):
    return orders.WorkOrder.from_fields(fields(**changes))


def draft(spec):
    return f"Type: procedure\ngoal: {spec.goal}\nwhen: {spec.anchor}\naction: Add matching quantities."


def authentic(role, tier, system, request, **kwargs):
    fmt = kwargs["response_format"]["json_schema"]
    assert fmt["strict"] and not kwargs["repair_json"]
    assert tier == "fast"
    data = json.loads(request)
    if fmt["name"] == "era_order_read_v2":
        assert role in {"fa", "verifier"}
        assert "input" in data["proposal"]["invocation"]
        assert "answer" not in request and "expected" not in request and "artifact_id" not in request
        return {"decision": "faithful", "basis": "Same scope."}
    assert fmt["name"] == "era_order_typing_v5" and role == "fa"
    assert data["proposed_artifact"]["body_sha256"]
    return {"decision": "faithful", "conflict": "none", "basis": "Method matches requested domain."}


@pytest.mark.parametrize(
    "schema,positive,negative",
    [
        ({"type": "string", "minLength": 1, "maxLength": 5}, ["©", "ab\ncd"], ["", "abcdef", False]),
        ({"type": "null"}, [None], [0, "null", False]),
        ({"type": "boolean"}, [True, False], ["true", 1, None]),
        ({"type": "number", "maximum": 12}, [1, 0.1, -3.4], [13, float("inf"), True, float("nan")]),
        ({"type": "object", "additionalProperties": True}, [{}, {"a": [1, 2]}], [{2: 3}, {"a": float("inf")}]),
        ({"type": "array", "items": {"type": "integer"}}, [[3, 5], []], [[False], [True], [3.0], (1, 2)]),
    ],
)
def test_domain_and_output_use_identical_structural_checks(schema, positive, negative):
    spec = contract(input_schema=schema, output_schema=schema)
    for v in positive:
        assert spec.accepts_input(v) and spec.accepts_output(v)
        text = spec.bind(v, details="Run this once.")
        view = spec.invocation(text)
        assert spec.prompt(text) == text
        assert spec.prompt(text[len(spec.prompt("")) :]) == text
        assert view == {"input": v, "details": "Run this once."}
    for v in negative:
        assert not spec.accepts_input(v) and not spec.accepts_output(v)
        with pytest.raises(ValueError):
            spec.bind(v)


@pytest.mark.parametrize(
    "bad",
    [
        {"answer": "a"},
        {"expected": []},
        {"id": 13},
        {"weight": 4},
        {"artifact_id": "id"},
        {"revision": True},
        {"revision": 0},
        {"revision": 1.0},
        {"revision": "1"},
        {"revision": 2**53},
        {"schema": "v1"},
        {"constraints": "scope"},
        {"constraints": ["k", "k"]},
        {"criterion": ""},
        {"criterion": "first\nsecond"},
        {"operator": "Bad()/tool"},
        {"goal": "map.\nInjected"},
        {"input_schema": {"type": "object", "required": ["missing"]}},
        {"output_schema": {"type": "array"}},
        {"input_schema": {"type": "string", "pattern": "x"}},
        {"input_schema": {"type": "array", "items": {}, "maxItems": -1}},
        {"input_schema": {"type": "not_json"}},
        {"input_schema": {"type": "integer", "enum": [True, 2]}},
        {"input_schema": {"type": "object", "properties": {"v": {"type": "none"}}}},
        {"output_schema": {"type": "string", "minLength": 7, "maxLength": 4}},
        {"output_schema": {"type": "number", "minimum": float("nan")}},
        {"output_schema": {"type": "number", "enum": [1.0, 1]}},
        {"output_schema": {"type": "string", "default": "correct"}},
    ],
)
def test_reject_unknown_fields_and_ill_typed_contracts(bad):
    with pytest.raises(ValueError):
        contract(**bad)


def test_no_aliasing_and_no_invocation_data_in_index():
    source = fields()
    spec = orders.WorkOrder.from_fields(source)
    identifier = digest(source)
    source["input_schema"]["items"]["required"].clear()
    spec.input_schema.clear()
    spec.as_dict()["constraints"].clear()
    assert spec.contract_sha256 == identifier == digest(spec.as_dict())
    assert spec.constraints and not spec.accepts_input([{"qty": 2}])
    with pytest.raises(FrozenInstanceError):
        spec.goal = "Modified"
    text = spec.bind([{"location": "num", "qty": -1}], details="private invocation")
    assert "private invocation" in text
    assert "private invocation" not in canonical(spec.proposal())
    assert spec.invocation(text)["input"][0] == {"location": "num", "qty": -1}
    changes = {"qty": 10, "location": "col"}
    assert not spec.accepts_input([changes])
    assert not spec.accepts_input([{**changes, "qty": 2, "extra": False}])
    assert not spec.accepts_input([{**changes, "qty": 2, "location": "other"}])


def test_trusted_host_must_supply_a_well_formed_invocation():
    spec = contract()
    text = spec.bind([{"location": "num", "qty": -1}])
    for changed in (
        text.replace("revision 7", "revision 8", 1),
        text.replace(":-1", ":43"),
        text.replace('"input":[', '"input":[],"input":['),
        text + " ",
        text.replace('"details":""', '"answer":"x","details":""'),
    ):
        with pytest.raises(ValueError):
            with orders.owner_request(changed, order=spec):
                pytest.fail("unvalidated request")
        with pytest.raises(ValueError):
            spec.facts(changed, available=True)
    with pytest.raises(ValueError):
        spec.facts(text, available=1)


def test_publish_transfer_and_operator_evidence(monkeypatch):
    votes = []

    def spy(role, *args, **kwargs):
        votes.append(role)
        return authentic(role, *args, **kwargs)

    monkeypatch.setattr(orders.llm, "ask_role_json", spy)
    spec = contract()
    author = spec.bind([{"location": "col", "qty": 2}])
    reader = spec.bind([{"location": "num", "qty": 3}])
    with orders.owner_request(author, order=spec):
        row = memory_situation.resolve_situation(author, task_scope="writer")
        assert not row["facts"]
        card = beacon.validate_metadata(orders.proposed_type(draft(spec))["beacon"])
        with orders.owner_request("independent"):
            assert orders.proposed_type(draft(spec)) is None
        assert orders.declared_readings(TaskFragments(reader, "other")) is None
    with orders.owner_request(reader, order=spec):
        request = memory_situation.resolve_situation(reader, task_scope="reader")
        assert resolve_address(request, {"stored": card})["artifact_ids"] == ["stored"]
    assert votes == ["fa", "verifier", "fa", "fa", "verifier"]
    assert all(beacon.evaluate_condition(c, request["facts"])["state"] == "unknown" for c in card["pre"])
    live = spec.facts(reader, available=True)
    assert all(beacon.evaluate_condition(c, live)["state"] == "true" for c in card["pre"])
    assert "output.matches_reference" not in live
    assert all(beacon.evaluate_condition(c, live)["state"] == "unknown" for c in card["post"])
    absent = spec.facts(reader, available=False)
    assert any(beacon.evaluate_condition(c, absent)["state"] == "false" for c in card["pre"])


@pytest.mark.parametrize(
    "changes",
    [
        {"revision": 8},
        {"standard": "MERGE-3"},
        {"constraints": []},
        {"operator": "reconcile"},
        {"input_schema": {"type": "array", "items": {"type": "object", "additionalProperties": True}}},
        {"output_schema": {"type": "string"}},
        {"criterion": "Subtract every quantity."},
        {"relation": "different to original"},
        {"goal": "Чужая задача"},
    ],
)
def test_incompatible_contract_never_returns_old_card(monkeypatch, changes):
    monkeypatch.setattr(orders.llm, "ask_role_json", authentic)
    spec, other = contract(), contract(**changes)
    row = [{"location": "num", "qty": 1}]
    new_text = other.bind(row)
    old_card = beacon.validate_metadata(spec.proposal())
    with orders.owner_request(new_text, order=other):
        decoded = memory_situation.resolve_situation(new_text, task_scope="reader")
        assert not resolve_address(decoded, {"old": old_card})["artifact_ids"]
        with pytest.raises(ValueError):
            orders.proposed_type(draft(spec))
    assert spec.contract_sha256 != other.contract_sha256
    assert any(beacon.evaluate_condition(c, other.facts(new_text, available=True))["state"] == "false" for c in old_card["pre"])


@pytest.mark.parametrize("veto_role", ["fa", "verifier"])
def test_disagreement_and_typing_veto_cannot_be_overruled(monkeypatch, veto_role):
    spec = contract()
    text = spec.bind([{"location": "num", "qty": 1}])

    def deny(role, *a, **kw):
        vote = authentic(role, *a, **kw)
        if role == veto_role:
            vote["decision"] = "incompatible"
        return vote

    monkeypatch.setattr(orders.llm, "ask_role_json", deny)
    with orders.owner_request(text, order=spec):
        with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
            memory_situation.resolve_situation(text, task_scope="reader")
        if veto_role == "fa":
            with pytest.raises(ValueError, match="incompatible_work_order"):
                orders.proposed_type(draft(spec))


def test_legacy_numeric_work_order_still_works():
    old = dict(
        goal="Compute tariffs",
        relation="inputs to result",
        standard="ABC",
        operator="tool",
        revision=1,
        domain=dict(min_length=2, max_length=8, min_value=0, max_value=10),
    )
    assert isinstance(orders.WorkOrder.from_fields(old), orders.WorkOrder)


def test_named_operator_requires_own_observation_and_separate_result(monkeypatch):
    monkeypatch.setattr(orders.llm, "ask_role_json", authentic)
    spec = contract(operator="warehouse_totals")
    text = spec.bind([{"location": "num", "qty": 2}])
    with orders.owner_request(text, order=spec):
        card = beacon.validate_metadata(orders.proposed_type(draft(spec))["beacon"])
        situation = memory_situation.resolve_situation(text, facts=spec.facts(text, available=True), task_scope="tool")
    facts = situation["facts"]
    assert all(beacon.evaluate_condition(row, facts)["state"] == "true" for row in card["pre"])
    (condition,) = [row for row in card["pre"] if row["fact"] == "tool.warehouse_totals.available"]
    facts["tool.manual.available"] = facts.pop("tool.warehouse_totals.available")
    assert beacon.evaluate_condition(condition, facts)["state"] == "unknown"
    # A wrong number may have a valid result format. Only an observed comparison can satisfy the check.
    assert spec.accepts_output(24) and spec.accepts_output(2)
    (post,) = card["post"]
    assert beacon.evaluate_condition(post, facts)["state"] == "unknown"
    assert beacon.evaluate_condition(post, {"output.matches_reference": False})["state"] == "false"
    assert beacon.evaluate_condition(post, {"output.matches_reference": True})["state"] == "true"


@pytest.mark.parametrize("suffix", ["\nwhen: old edition", "\naction: unsupported secondary operation"])
def test_ambiguous_marker_cannot_be_authorized_by_positive_vote(monkeypatch, suffix):
    spec = contract()
    text = spec.bind([{"location": "col", "qty": 1}])
    monkeypatch.setattr(orders.llm, "ask_role_json", authentic)
    with orders.owner_request(text, order=spec):
        with pytest.raises(ValueError, match="incompatible_work_order"):
            orders.proposed_type(draft(spec) + suffix)


def test_request_size_and_recursion_are_bounded():
    with pytest.raises(ValueError):
        contract(input_schema={"type": "string"}).bind("я" * 130_000)
    value = {}
    value["nested"] = value
    with pytest.raises(ValueError):
        contract(input_schema={"type": "object", "additionalProperties": True}).bind(value)
    schema = {"type": "integer"}
    for _ in range(13):
        schema = {"type": "array", "items": schema}
    with pytest.raises(ValueError):
        contract(input_schema=schema)


@pytest.mark.parametrize("char", ["q", "я", "猫", "🐾"])
def test_network_size_is_exact_on_the_complete_invocation(char):
    spec = contract(input_schema={"type": "string"})
    value = char * (65_536 - len(spec.bind("")))
    assert spec.accepts_input(value)
    wire = spec.bind(value)
    assert len(wire) == 65_536 and spec.invocation(wire)["input"] == value
    for data, details in ((value + char, ""), (value, "a"), (value[:-1], "\n")):
        assert not spec.accepts_input(data, details)
        with pytest.raises(ValueError, match="work_order_too_large"):
            spec.bind(data, details)
    with pytest.raises(ValueError, match="work_order_too_large"):
        spec.invocation(wire + " ")
    assert spec.accepts_input(value[:-2], "\n")


def test_input_validation_counts_actual_wrapper_depth():
    spec = contract(input_schema={"type": "object", "additionalProperties": True})
    value = 0
    for _ in range(31):
        value = {"k": value}
    assert spec.accepts_input(value) and spec.invocation(spec.bind(value))["input"] == value
    value = {"k": value}
    assert not spec.accepts_input(value)
    with pytest.raises(ValueError, match="work_order_nesting"):
        spec.bind(value)


@pytest.mark.parametrize("label", ["café", "cafe\u0301", "हिन्दी", "麦", "İmage", "ß" * 120])
def test_unicode_label_survives_owner_and_beacon(monkeypatch, label):
    spec = contract(goal=label, relation=label + " to count" if len(label) < 120 else "text to count")
    assert spec.goal == label
    text = spec.bind([{"location": "num", "qty": 1}])
    monkeypatch.setattr(orders.llm, "ask_role_json", authentic)
    with orders.owner_request(text, order=spec):
        row = memory_situation.resolve_situation(text, task_scope="unicode")
        card = beacon.validate_metadata(orders.proposed_type(draft(spec))["beacon"])
        assert resolve_address(row, {"actual": card})["artifact_ids"] == ["actual"]


@pytest.mark.parametrize("label", ["ß" * 121, "\u0301attached", "new \u0301word", "a. sentence"])
def test_unusable_labels_rejected_before_publication(label):
    for k in ("goal", "relation"):
        with pytest.raises(ValueError, match="invalid_order_label"):
            contract(**{k: label})


@pytest.mark.parametrize("low,high", [(0.1, 0.5), (-1.9, -1.2), (-0.9, -0.1), (2.1, 2.1)])
def test_empty_integer_interval_rejected(low, high):
    schema = {"type": "integer", "minimum": low, "maximum": high}
    for k in ("input_schema", "output_schema"):
        with pytest.raises(ValueError, match="invalid_order_schema"):
            contract(**{k: schema})
    assert contract(input_schema={**schema, "type": "number"}).accepts_input(low)


def test_integer_limits_with_fractional_bounds_can_contain_an_integer():
    spec = contract(input_schema={"type": "integer", "minimum": -0.9, "maximum": 0.5})
    assert spec.accepts_input(0)
    assert not any(spec.accepts_input(value) for value in (False, 0.0, -1, 1))
