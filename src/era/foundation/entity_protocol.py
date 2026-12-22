"""Versioned contracts for the isolated batch and invoice interpretation pilot."""

from __future__ import annotations

from .task_fact_protocol import ENTITY_FACT_SCHEMA

DICTIONARY = "batch-invoice-v1"
POLICY = "bound-entity-shadow-v2"
FIELDS = {
    "batch.serial": "Exact identifier assigned to a batch",
    "batch.status": "Current lifecycle of a batch, including recall",
    "invoice.number": "Exact invoice number",
    "invoice.serial": "Serial identifier of the invoice",
    "invoice.status": "Validity of the invoice",
    "machine.serial": "Serial identifier of the machine",
}
STATUSES = {"batch.status": ("active", "cancelled"), "invoice.status": ("valid", "void")}
KINDS = ("batch", "invoice", "machine")


def _object(**fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _array(items: dict, size: int) -> dict:
    return {"type": "array", "items": items, "maxItems": size}


def _enum(options: tuple[str, ...]) -> dict:
    return {"type": "string", "enum": list(options)}


def entity_format() -> dict:
    """Strict response shape shared by model transport and local replay."""
    token = {"type": "string", "minLength": 1, "maxLength": 40}
    pos = {"type": "integer", "minimum": 0}
    location = {"fragment_id": token, "span": {**_array(pos, 2), "minItems": 2}}
    entity = _object(id=token, type=_enum(KINDS), **location)
    claim = _object(
        id=token,
        entity=token,
        field=_enum(tuple(FIELDS)),
        value={"type": "string", "minLength": 1, "maxLength": 240},
        mode=_enum(("asserted", "negated", "revoked", "hypothetical")),
        time=_enum(("current", "past", "future")),
        replaces=_array(token, 64),
        evidence={"anyOf": [_object(**location), {"type": "null"}]},
        **location,
    )
    schema = _object(
        schema=_enum((ENTITY_FACT_SCHEMA,)),
        target={"anyOf": [token, {"type": "null"}]},
        coverage=_array(token, 128),
        entities=_array(entity, 32),
        claims=_array(claim, 64),
    )
    return {"type": "json_schema", "json_schema": {"name": "era_task_facts_v3", "strict": True, "schema": schema}}
