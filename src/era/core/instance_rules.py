"""Bounded three-valued predicates over a selected entity. Comparison mode only."""

from __future__ import annotations

import math
from typing import Any

from ..foundation.semantic_protocol import field_definition

VERSION = "era-instance-condition-v1"


def _number(value: object) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _tree(node: object, fields: dict, units: dict, depth: int, count: list[int]) -> bool | None:
    count[0] += 1
    if depth > 8 or count[0] > 128 or not isinstance(node, dict):
        raise ValueError("invalid_condition_tree")
    if set(node) == {"not"}:
        child = _tree(node["not"], fields, units, depth + 1, count)
        return None if child is None else not child
    for op in ("all", "any"):
        if set(node) != {op}:
            continue
        items = node[op]
        if not isinstance(items, list) or not 1 <= len(items) <= 32:
            raise ValueError("invalid_condition_group")
        children = [_tree(c, fields, units, depth + 1, count) for c in items]
        decisive = op == "any"
        if decisive in children:
            return decisive
        return None if None in children else not decisive
    right_ref = "field" in node
    if set(node) not in ({"fact", "op", "field"}, {"fact", "op", "value"}, {"fact", "op", "value", "unit"}):
        raise ValueError("invalid_instance_condition")
    name, op = node["fact"], node["op"]
    if op not in ("eq", "ne", "gt", "lt", "gte", "lte"):
        raise ValueError("invalid_instance_op")
    names = [name, node["field"]] if right_ref else [name]
    if not all(isinstance(k, str) and k.startswith("declared.") and field_definition(k) for k in names):
        raise ValueError("invalid_instance_field")
    if right_ref and node["field"].split(".")[1:3] != name.split(".")[1:3]:
        raise ValueError("incompatible_operand")
    if any(k not in fields for k in names):
        return None
    left = fields[name]["value"]
    right = fields[node["field"]]["value"] if right_ref else node["value"]
    left_unit = units.get(name)
    right_unit = units.get(node["field"]) if right_ref else node.get("unit")
    if left_unit != right_unit:
        return None
    if name.startswith("declared.number."):
        if not _number(left) or not _number(right):
            raise ValueError("invalid_numeric_operand")
    elif op not in ("eq", "ne") or type(left) is not type(right) or type(left) not in (bool, str):
        raise ValueError("invalid_typed_operand")
    if op in ("eq", "ne"):
        return bool(left == right) == (op == "eq")
    if op in ("lt", "gt"):
        return bool(left < right if op == "lt" else left > right)
    return bool(left <= right if op == "lte" else left >= right)


def compare(graph: dict, rule: dict, *, target: str | None = None) -> dict[str, Any]:
    """Explain a shadow decision. This result cannot be presented as a delivery permission."""
    if set(rule) != {"schema", "kind", "condition", "units"} or rule["schema"] != VERSION or not isinstance(rule["units"], dict):
        raise ValueError("invalid_instance_contract")
    if not isinstance(rule["kind"], str) or not rule["kind"].isidentifier():
        raise ValueError("invalid_instance_kind")
    for field, unit in rule["units"].items():
        if not isinstance(field, str) or not field.startswith(f"declared.number.{rule['kind']}.") or not field_definition(field):
            raise ValueError("invalid_instance_unit")
        if not isinstance(unit, str) or not unit.isprintable() or not unit.strip() or len(unit) > 32:
            raise ValueError("invalid_instance_unit")
    objects = [v for v in graph["objects"] if v["kind"] == rule["kind"] and (target is None or v["instance"] == target)]
    from .decision_policy import is_strict

    # This compares applicability, not the truth of an unobserved operand.
    result = {"mode": "compare", "decision": "FALSE" if is_strict() else "UNKNOWN", "reason": graph["state"]}
    if graph["state"] != "ready":
        return result
    if len(objects) != 1:
        return {**result, "reason": "clarification_required"}
    outcome = _tree(rule["condition"], objects[0]["fields"], rule["units"], 0, [0])
    if outcome is None:
        return {**result, "reason": "missing_or_incompatible_operand"}
    return {**result, "decision": "TRUE" if outcome else "FALSE", "reason": "matched" if outcome else "condition_mismatch"}
