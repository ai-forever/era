"""Define the structured output schema for typing a memory item."""

from __future__ import annotations


def typing_response_format() -> dict:
    """Generic wire contract for strict beacon typing; no task-specific labels.

    Keep optional contracts as object variants, including observation sources
    and dynamic public-query argument names. Semantic checks, cross references,
    uniqueness and supported runtime tools remain in the existing validators.
    """
    from copy import deepcopy

    def obj(properties: dict) -> dict:
        return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}

    def variants(base: dict, optional: dict) -> dict:
        rows = [dict(base)]
        for name, schema in optional.items():
            rows += [{**row, name: schema} for row in list(rows)]
        return {"anyOf": [obj(row) for row in rows]}

    def array(items: dict, maximum: int | None = None, minimum: int = 0) -> dict:
        return {"type": "array", "items": items, "minItems": minimum, **({"maxItems": maximum} if maximum is not None else {})}

    text = {"type": "string", "minLength": 1, "pattern": r"[\s\S]*\S[\s\S]*"}
    label = {**text, "maxLength": 240}
    scalar = {"type": ["string", "number", "boolean"]}

    def condition(require_id: bool = False) -> dict:
        rows = []
        for operations, value in (
            (["eq", "ne"], scalar),
            (["in"], array(scalar, 64, 1)),
            (["gte", "lte"], {"type": "number"}),
            (["exists"], {"type": "boolean", "const": True}),
        ):
            base = {"fact": label, "op": {"type": "string", "enum": operations}}
            if require_id:
                base["id"] = label
            optional: dict[str, object] = {} if require_id else {"id": label}
            if operations == ["exists"]:
                optional["value"] = value
            else:
                base["value"] = value
            rows.extend(variants(base, optional)["anyOf"])
        return {"anyOf": rows}

    selector = array({"anyOf": [{"type": "integer", "minimum": 0, "maximum": 99999}, {"type": "string", "minLength": 1, "maxLength": 120}]}, 16)
    parameter = {
        "anyOf": [obj({"literal": {"anyOf": [{"type": "string", "maxLength": 4000}, {"type": ["number", "boolean", "null"]}]}}), obj({"public_ref": selector})]
    }
    name = {"type": "string", "pattern": r"^[a-z][a-z0-9_]{0,95}$"}
    source = {
        "anyOf": [
            obj({"kind": {"type": "string", "const": "resource_json"}, "path": {"type": "string", "minLength": 1, "maxLength": 500}}),
            obj(
                {
                    "kind": {"type": "string", "const": "public_query"},
                    "app": name,
                    "operation": name,
                    "arguments": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                        "maxProperties": 32,
                        "patternProperties": {r"^[a-z][a-z0-9_]{0,95}$": parameter},
                        "additionalProperties": False,
                    },
                }
            ),
        ]
    }
    observation = {"fact": label, "source": source, "selector": selector, "ttl_seconds": {"type": "integer", "minimum": 1, "maximum": 60}}
    observations = array(
        {
            "anyOf": [
                obj({**observation, "predicate": {"type": "string", "enum": ["scalar", "count"]}}),
                obj({**observation, "predicate": {"type": "string", "const": "complete_collection"}, "total_selector": selector, "offset_selector": selector}),
            ]
        },
        32,
    )
    channel = obj({"constraint": label, "channel": {**label, "maxLength": 120}, "mode": {"type": "string", "enum": ["required", "forbidden"]}})
    beacon = variants(
        {
            "schema": {"type": "string", "const": "beacon-v1"},
            "address": obj({"goal": label, "relation": label, "constraints": array({"anyOf": [label, channel]}, 64)}),
            "pre": array(condition(), 64),
            "post": array(condition(require_id=True), 64, 1),
            "dependencies": array(variants({"artifact_id": text, "version": {"type": "integer", "minimum": 1}}, {"satisfied_by": condition()}), 64),
        },
        {"coverage": array(label, 64), "observations": observations},
    )
    runtime_pre = {"anyOf": [obj({"tool": text}), obj({"env": text}), obj({"tool": text, "env": text})]}
    properties = {
        "kind": {"type": "string", "enum": ["знание", "skill", "tool"]},
        "title": {"type": "string", "maxLength": 200},
        "preconditions": {"type": "string"},
        "pre": array(runtime_pre),
        "subnet": {"type": "string", "maxLength": 60},
        "topic": {"type": "string"},
        "beacon": beacon,
    }
    return deepcopy({"type": "json_schema", "json_schema": {"name": "era_beacon_typing_v1", "strict": True, "schema": obj(properties)}})
