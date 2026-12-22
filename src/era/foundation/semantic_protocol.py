"""Versioned, text-only field contracts and the strict FA wire format."""

from __future__ import annotations

from .task_fact_protocol import ACTION_CONFIRMATIONS, BATCH_FIELDS, MAX_CONDITIONS, MAX_FACT_NAME, MODES, ROLES, TIMES

SCHEMA = "era-semantic-fields-v1"
DICTIONARY = "task-fields-v1"
DECLARED_DICTIONARY = "task-fields-v2"
MAX_FRAGMENTS = 128

# These are instruction parameters only. The prefix is part of the stored
# fact key, never an alias for an observation, approval or runtime capability.
DECLARED_PREFIX = "declared."
_DECLARED_TYPES = {
    "string": ("parameter", "string", "Exact text"),
    "identifier": ("identifier", "string", "Entire literal identifier"),
    "number": ("parameter", "number", "Exact signed number without conversion"),
    "boolean": ("parameter", "boolean", "Explicit true or false literal"),
}

# These are aliases for task declarations, never observed host state. There is
# deliberately no catch-all role for unknown fields or live capabilities.
_ALIASES = {
    "permission": {"permit", "permit.granted", "permission", "permission.granted", "разрешение"},
    "possession": {"archive.available", "document.attached", "document.provided", "secret.available", "order.secret.available"},
    "origin": {"origin", "sender", "source", "route.origin", "route.source", "route.sender", "отправитель", "источник"},
    "destination": {
        "destination",
        "stand",
        "target.stand",
        "recipient",
        "receiver",
        "route.destination",
        "shipping.destination",
        "route.recipient",
        "order.stand",
        "order.registration.stand",
        "order.registration.target",
        "стенд",
        "получатель",
    },
    "parameter": {
        "zone",
        "name",
        "color",
        "colour",
        "count",
        "quantity",
        "score",
        "size",
        "format",
        "language",
        "country",
        "city",
        "region",
        "order.region",
        "routing.policy",
        "category",
        "label",
        "currency",
        "currency.code",
        "order.customer",
        "payment.currency",
        "order.currency",
        "invoice.currency",
        "зона",
        "цвет",
        "валюта",
        "формат",
        "количество",
    },
    "identifier": {"machine", "id", "code", "sku", "serial", "identifier", "order.number", "invoice.number", "номер", "код"},
    "amount": {"amount", "payment", "sum", "price", "total", "fee", "сумма", "платёж", "оплата", "цена"},
}
_ALIASES["identifier"].update(
    f"{owner}.{key}"
    for owner in ("order", "invoice", "machine", "customer", "vendor", "product", "item", "shipment", "payment")
    for key in ("id", "serial", "code", "number", "identifier", "sku")
)
_ALIASES["amount"].update({"payment.amount", "order.amount", "invoice.amount", "order.total", "order.price"})
_ALIASES["amount"].update({f"{key}.{unit}" for key in _ALIASES["amount"] for unit in ("rub", "eur", "usd", "gbp", "jpy", "cny", "inr")})
_ROLE = {alias: role for role, names in _ALIASES.items() for alias in names}
_MEANING = {
    "amount": ("number", "Exact signed amount in the named major currency unit if specified, otherwise as stated"),
    "origin": ("string", "Starting point or sender of the requested transfer"),
    "destination": ("string", "Intended endpoint or recipient of the requested transfer"),
    "identifier": ("string", "Entire literal identifier assigned to the named owner"),
    "permission": ("boolean", "Explicit current permit declared for this task and action, never system access"),
    "possession": ("boolean", "Explicit declaration that the named material was supplied or expressly granted for this task"),
    "parameter": ("literal", "Exact text or numeric parameter stated for this task"),
}


def field_key(field: str) -> str:
    """Canonical spelling of a dictionary key, independent of the card's spelling."""
    return field.casefold().replace(" ", ".").replace("_", ".").replace("-", ".")


def field_definition(field: str) -> dict[str, str] | None:
    """Resolve a fixed alias or declared.<type>.<owner>.<attribute> without changing its key."""
    if field.startswith(DECLARED_PREFIX):
        parts = field.split(".")
        if len(parts) != 4 or len(field) > MAX_FACT_NAME or field != field.casefold():
            return None
        _, kind, owner, attribute = parts
        if kind not in _DECLARED_TYPES or not all(p.isidentifier() and p[0].isalpha() for p in (owner, attribute)):
            return None
        if owner in {"host", "runtime", "capabilities"} or f"{owner}.{attribute}" in ACTION_CONFIRMATIONS | BATCH_FIELDS:
            return None
        declared_role, type_name, description = _DECLARED_TYPES[kind]
        meaning = f"{description} for {owner}.{attribute} stated in this task. Never resource state, access rights or action approval."
        return {"field": field, "role": declared_role, "type": type_name, "meaning": meaning}
    role = _ROLE.get(field_key(field))
    if role is None:
        return None
    type_name, meaning = _MEANING[role]
    return {"field": field, "role": role, "type": type_name, "meaning": meaning}


def is_declared_number(field: str) -> bool:
    """Limit numeric equivalence to valid declared numeric parameters, never identifiers or money."""
    return field.startswith("declared.number.") and field_definition(field) is not None


def _object(**fields: dict) -> dict:
    return {"type": "object", "properties": fields, "additionalProperties": False, "required": list(fields)}


def _enum(values: tuple[str, ...]) -> dict:
    return {"type": "string", "enum": list(values)}


def _array(items: dict, limit: int) -> dict:
    return {"type": "array", "maxItems": limit, "items": items}


def response_format() -> dict:
    """Create the same closed transport schema for both independent readings and replay."""
    token = {"type": "string", "minLength": 1, "maxLength": 40}
    location = {"fragment_id": token, "span": {**_array({"type": "integer", "minimum": 0}, 2), "minItems": 2}}
    literal = {"type": "string", "minLength": 1, "maxLength": MAX_FACT_NAME}
    claim = _object(
        id=token,
        entity=token,
        field=literal,
        role=_enum(ROLES),
        value={"anyOf": [literal, {"type": "number"}, {"type": "boolean"}]},
        time=_enum(TIMES),
        mode=_enum(MODES),
        replaces=_array(token, MAX_CONDITIONS),
        evidence={"anyOf": [_object(**location), {"type": "null"}]},
        **location,
    )
    schema = _object(
        schema=_enum((SCHEMA,)),
        coverage=_array(token, MAX_FRAGMENTS),
        entities=_array(_object(id=token, **location), MAX_CONDITIONS),
        claims=_array(claim, MAX_CONDITIONS),
    )
    return {"type": "json_schema", "json_schema": {"name": SCHEMA.replace("-", "_"), "strict": True, "schema": schema}}
