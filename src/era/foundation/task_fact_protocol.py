"""Closed wire formats for task fact extraction and local verification."""

ACTION_CONFIRMATIONS = frozenset({"shipment.approved_serial", "cancellation.approved_serial"})
BATCH_FIELDS = frozenset({"batch", "batch.serial", "batch.status", "batch.id", "batch.number"})
ENTITY_FACT_SCHEMA = "era-task-facts-v3"
TASK_FACT_SCHEMA = "era-task-facts-v1"
TASK_TEXT_POLICY = "era-task-text-v5"
TYPED_FACT_SCHEMA = "era-task-facts-v2"
ROLES = ("permission", "possession", "amount", "identifier", "destination", "origin", "parameter")
TIMES = ("current", "past", "future", "unknown")
MODES = ("asserted", "denied", "conditional", "requested", "revoked", "unknown")
MAX_CONDITIONS = 64
MAX_FACT_NAME = 240


def task_fact_response_format(*, legacy: bool = False) -> dict:
    """Return the strict transport schema. Local verification, not the provider, decides what is accepted."""
    schema = TASK_FACT_SCHEMA if legacy else TYPED_FACT_SCHEMA
    claim: dict = {
        "type": "object",
        "properties": {
            "fact": {"type": "string", "minLength": 1, "maxLength": MAX_FACT_NAME},
            "value": {"anyOf": [{"type": "string", "maxLength": 500}, {"type": "number"}, {"type": "boolean"}]},
            "fragment_id": {"type": "string", "minLength": 1, "maxLength": 40},
            "subject": {"type": "string", "minLength": 1, "maxLength": 240},
            "role": {"type": "string", "enum": list(ROLES)},
            "time": {"type": "string", "enum": list(TIMES)},
            "mode": {"type": "string", "enum": list(MODES)},
            "replaces_fragment_id": {"anyOf": [{"type": "string", "minLength": 1, "maxLength": 40}, {"type": "null"}]},
        },
        "required": ["fact", "value", "fragment_id", "subject", "role", "time", "mode", "replaces_fragment_id"],
        "additionalProperties": False,
    }
    if legacy:
        claim["required"] = ["fact", "value", "fragment_id"]
        claim["properties"] = {k: claim["properties"][k] for k in claim["required"]}
    properties = {"schema": {"type": "string", "enum": [schema]}, "facts": {"type": "array", "maxItems": MAX_CONDITIONS, "items": claim}}
    return {
        "type": "json_schema",
        "json_schema": {
            "name": schema.replace("-", "_"),
            "strict": True,
            "schema": {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False},
        },
    }
