"""Instruction-only field contracts and dual readings, without a model or owner database."""

from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from era.core import semantic_decision, semantic_fields
from era.experience import semantic_reading
from era.foundation.semantic_protocol import field_definition
from .test_entity_preview import _graph
from .test_semantic_fields import _loc, _reading


def _read(text, fields, answers, *, policy="fields", scope="job", wanted="private-card-value"):
    pre = [{"fact": key, "op": "eq", "value": wanted} for key in fields]
    with patch.object(semantic_reading.llm, "ask_role_json", side_effect=answers) as ask:
        result = semantic_reading.establish(text, scope, pre, batch_policy=policy, field_policy=policy)
    return result, ask


@pytest.mark.parametrize("policy", ["semantic", "fields"])
@pytest.mark.parametrize(
    "field,subject,role,phrase,value",
    [
        ("declared.string.ткань.узор", "Ткань", "parameter", "ёлочка", "ёлочка"),
        ("declared.identifier.motor_part.lot", "Motor", "identifier", "001-Z", "001-Z"),
        ("declared.number.sensor.threshold", "Sensor", "parameter", "−3.25", -3.25),
        ("declared.boolean.layout.duplex", "Layout", "parameter", "false", False),
        ("declared.boolean.report.indexed", "Report", "parameter", "true", True),
        ("ORDER-ID", "Order", "identifier", "A-88", "A-88"),
    ],
)
def test_typed_parameters_are_blind_and_replayable(policy, field, subject, role, phrase, value):
    f, a = _reading(f"{subject}: {phrase}.", subject, field, role, phrase, value)
    b = deepcopy(a)
    a["claims"][0]["id"] = "only-first-reader"
    result, ask = _read(f.task_text, [field, "service.online"], [a, b], policy=policy)
    first, second = ask.call_args_list
    assert [first.args[0], second.args[0]] == ["fa", "verifier"]
    assert first.args[2] != second.args[2] and first.args[3] == second.args[3]
    data = json.loads(first.args[3])
    assert data["fields"] == [field_definition(field)]
    assert data["dictionary"] == ("task-fields-v2" if field.startswith("declared.") else "task-fields-v1")
    for call in ask.call_args_list:
        assert call.kwargs["repair_json"] is False
        assert all(secret not in str(call) for secret in ("private-card-value", "only-first-reader", "service.online"))
    assert result["decisions"] == {field: "confirmed", "service.online": "host_required"}
    (item,) = result["facts"]
    assert item["fact"] == field and type(item["value"]) is type(value) and item["value"] == value
    source = item["source"]
    link = semantic_decision.binding(source, value)
    assert semantic_decision.verify(f, source, value, field, result, link)
    assert not semantic_decision.verify(f, source, value, "runtime.state", result, link)
    result["readings"]["fields"]["verifier"]["claims"].clear()
    assert not semantic_decision.verify(f, source, value, field, result, link)


def test_old_policy_uses_independent_batch_graphs_too():
    f, graph = _graph()
    result, ask = _read(f.task_text, ["batch.serial", "shipment.approved_serial"], [graph, graph], scope="isolated")
    assert [c.args[0] for c in ask.call_args_list] == ["fa", "verifier"]
    assert {row["fact"]: row["value"] for row in result["facts"]} == {"batch.serial": "0042", "batch.status": "active"}
    assert result["decisions"]["shipment.approved_serial"] == "host_required"


@pytest.mark.parametrize("policy", ["semantic", "fields"])
def test_unknown_and_reserved_names_never_trigger_a_read(policy):
    names = [
        "machine.online",
        "host.config",
        "file.exists",
        "domain.custom",
        "declared.permissions.task.write",
        "declared.boolean.runtime.ready",
        "declared.boolean.host.enabled",
        "declared.identifier.cancellation.approved_serial",
        "declared.string.batch.serial",
        "declared.string.owner",
        "declared.string.owner.extra.part",
        "declared.identifier..tag",
        "declared.string.owner.123",
        "declared.string.owner.inject instructions",
        "declared_number_owner_value",
    ]
    result, ask = _read("Access granted.", names, [], policy=policy)
    ask.assert_not_called()
    assert result["decisions"] == dict.fromkeys(names, "host_required")
    assert not result["facts"]


@pytest.mark.parametrize("policy", ["host", "unsupported"])
def test_closed_policy_never_reads_declarations(policy):
    fields = ["declared.number.tank.capacity", "order.id", "batch.id"]
    result, ask = _read("Tank capacity 74.", fields, [], policy=policy)
    ask.assert_not_called()
    assert result["decisions"] == dict.fromkeys(fields, "host_required")


@pytest.mark.parametrize(
    "kind,role,phrase,value",
    [
        ("number", "parameter", "1", True),
        ("number", "parameter", "15", "15"),
        ("number", "parameter", "37", 38),
        ("string", "parameter", "15", 15),
        ("boolean", "parameter", "false", True),
        ("boolean", "parameter", "1", 1),
        ("boolean", "parameter", "granted", True),
        ("boolean", "permission", "true", True),
        ("identifier", "identifier", "015", 15),
        ("identifier", "parameter", "015", "015"),
    ],
)
def test_matching_reader_errors_cannot_bypass_the_declared_type(kind, role, phrase, value):
    key = f"declared.{kind}.panel.setting"
    f, pair = _reading(f"Panel {phrase}.", "Panel", key, role, phrase, value)
    result, ask = _read(f.task_text, [key], [pair, pair])
    assert ask.call_count == 2 and result["facts"] == []
    assert result["decisions"][key] == "invalid_reading"


def test_numeric_card_cannot_coerce_a_declared_identifier_even_on_replay():
    key = "declared.identifier.railcar.tag"
    f, graph = _reading("Railcar 55.", "Railcar", key, "identifier", "55", "55")
    result, _ = _read(f.task_text, [key], [graph, graph], wanted=55)
    assert result["facts"][0]["value"] == "55"
    record = result["readings"]["fields"]
    assert record["integer_fields"] == []
    with pytest.raises(ValueError, match="invalid_integer_fields"):
        semantic_decision.decide(f, {**record, "integer_fields": [key]})
    with pytest.raises(ValueError, match="invalid_independent_requests"):
        semantic_decision.decide(f, {**record, "verifier_request": record["fa_request"]})


def test_declared_owner_groups_are_independent_but_cannot_mix_entities():
    key = "declared.number.valve.opening"
    f, graph = _reading("Valve 5. Pump blue.", "Valve", key, "parameter", "5", 5)
    graph["entities"].append({"id": "p", **_loc(f, "Pump")})
    other = {**graph["claims"][0], "id": "c2", "entity": "p", "field": "declared.string.pump.paint", "value": "blue", **_loc(f, "blue")}
    graph["claims"].append(other)
    assert set(semantic_fields.project(f, [key, other["field"]], graph)) == {key, other["field"]}
    other["field"] = "declared.string.valve.paint"
    assert not semantic_fields.project(f, [key, other["field"]], graph)
    graph["claims"][0].update(field="declared.number.order.opening")
    other["field"] = "order.customer"
    assert not semantic_fields.project(f, ["declared.number.order.opening", "order.customer"], graph)


def test_number_validator_does_not_infer_polarity_or_revisions_from_other_statements():
    key = "declared.number.sensor.threshold"
    text = "Previous sample was negative. Sensor threshold 72. Sign of the other sample is negative."
    f, graph = _reading(text, "Sensor", key, "parameter", "72", 72)
    result, _ = _read(f.task_text, [key], [graph, graph])
    assert result["facts"][0]["value"] == 72
    graph["claims"][0]["value"] = -72
    rejected, _ = _read(f.task_text, [key], [graph, graph])
    assert not rejected["facts"]


@pytest.mark.parametrize("problem", ["disagreement", "missing", "host", "old_schema"])
def test_failed_reading_has_no_text_fallback(problem):
    key = "declared.string.fabric.pattern"
    f, a = _reading("Fabric striped.", "Fabric", key, "parameter", "striped", "striped")
    b = deepcopy(a)
    if problem == "missing":
        b.update(entities=[], claims=[])
    elif problem == "disagreement":
        b["claims"][0]["mode"] = "denied"
    elif problem == "host":
        b["claims"][0]["field"] = "service.online"
    else:
        b = {"schema": "era-task-facts-v2", "facts": []}
    result, ask = _read(f.task_text, [key], [a, b])
    assert result["facts"] == [] and ask.call_count == 2
    assert result["decisions"][key] in ("independent_readings_disagree", "invalid_reading")
