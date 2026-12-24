"""Define the situation encoding schema and ground literal task excerpts."""

from __future__ import annotations
import re

from ..foundation.runtime_io import is_sha256


SITUATION_ENCODING_SCHEMA = "beacon-situation-encoding-v2"
DUAL_SCHEMA = "beacon-situation-encoding-v4"
SCOPED_POLICY = "scoped-public-apps-v1"
SCOPED_FIELDS = frozenset({"goal", "relation", "coverage", "subquestions", "constraints", "channels"})
SITUATION_FRAGMENT_SCHEMA = "beacon-situation-encoding-v3"
_DISAGREEMENT_FIELDS = frozenset({"action", "goal", "relation", "constraints", "channels", "coverage", "sources", "subquestions", "unresolved_discriminators"})


def valid_disagreement_fields(fields: object) -> bool:
    """Only sorted protocol keys may leave the comparison, never user or model text."""
    return (
        isinstance(fields, list)
        and 0 < len(fields) <= len(_DISAGREEMENT_FIELDS)
        and all(type(key) is str and key in _DISAGREEMENT_FIELDS for key in fields)
        and fields == sorted(set(fields))
    )


def valid_catalog_evidence(failure: dict) -> bool:
    """An omitted source is not a contrary source. Both readers must have been checked."""
    proof = failure.get("catalog_evidence")
    fields = failure.get("disagreement_fields")
    if isinstance(proof, dict) and proof.get("policy") == SCOPED_POLICY:
        apps = proof.get("apps")
        return bool(
            set(proof) == {"policy", "apps", "scope_sha256", "task_sha256", "target_review_sha256"}
            and all(is_sha256(proof[key]) for key in ("scope_sha256", "task_sha256", "target_review_sha256"))
            and isinstance(apps, list)
            and 2 <= len(apps) <= 64
            and all(isinstance(app, str) and re.fullmatch(r"[a-z][a-z_]{0,39}", app) for app in apps)
            and apps == sorted(set(apps))
            and (
                (failure.get("error_code") == "unsupported_situation" and "disagreement_fields" not in failure)
                or (
                    failure.get("error_code") == "independent_readings_disagree"
                    and isinstance(fields, list)
                    and valid_disagreement_fields(fields)
                    and set(fields) <= SCOPED_FIELDS
                )
            )
        )
    if (
        not isinstance(proof, dict)
        or set(proof) - {"target_review_sha256"} != {"app", "readers", "task_sha256"}
        or not isinstance(fields, list)
        or not valid_disagreement_fields(fields)
    ):
        return False
    readers = proof["readers"]
    return bool(
        failure.get("error_code") == "independent_readings_disagree"
        and set(fields) <= {"goal", "relation", "subquestions", "sources"}
        and is_sha256(proof["task_sha256"])
        and isinstance(proof["app"], str)
        and re.fullmatch(r"[a-z][a-z0-9_]{0,239}", proof["app"])
        and isinstance(readers, list)
        and len(readers) == 2
        and all(type(flag) is bool for flag in readers)
        and (
            (not any(readers) and "sources" not in fields and is_sha256(proof.get("target_review_sha256")))
            or (any(readers) and "target_review_sha256" not in proof and ("sources" in fields or all(readers)))
        )
    )


class SituationEncodingError(ValueError):
    """A received encoder answer failed the local address protocol, not storage/auth."""

    response_sha256: str | None = None
    final_arbitration: bool = False
    disagreement_fields: tuple[str, ...] = ()
    catalog_evidence: dict | None = None


def situation_response_format(*, scoped: bool = False, schema: str = SITUATION_ENCODING_SCHEMA) -> dict:
    """Fresh generic transport schema; no task, candidate or expected labels.

    Provider enforcement complements, never replaces, the grounded decoder.
    Quoted provenance alone does not establish semantic faithfulness.
    """
    nonblank = {"type": "string", "minLength": 1, "pattern": r"[\s\S]*\S[\s\S]*"}
    label = {**nonblank, "maxLength": 240}
    address_label = {"anyOf": [{"type": "string", "enum": [""]}, label]}
    if schema not in (SITUATION_ENCODING_SCHEMA, SITUATION_FRAGMENT_SCHEMA, DUAL_SCHEMA):
        raise ValueError("unsupported_situation_schema")
    referenced = schema != SITUATION_ENCODING_SCHEMA
    witness = "fragment_id" if referenced else "source_quote"
    source: dict = {"type": "string", "pattern": "^f[0-9a-f]{24}$"} if referenced else {**nonblank, "maxLength": 2000}

    def evidence(name: str) -> dict:
        identifier = {**source, "pattern": r"^f[0-9a-f]{24}(?:@[1-9][0-9]{0,3})?$"} if referenced and name in ("constraint", "item") else source
        return {
            "type": "array",
            "maxItems": 64,
            "items": {"type": "object", "properties": {name: label, witness: identifier}, "required": [name, witness], "additionalProperties": False},
        }

    properties: dict[str, dict] = {
        "schema": {"type": "string", "enum": [schema]},
        "goal": address_label,
        "relation": address_label,
        "constraints": {"type": "array", "maxItems": 64, "items": label},
        "coverage": {"type": "array", "maxItems": 64, "items": label},
        "constraint_evidence": evidence("constraint"),
        "unresolved_discriminators": evidence("feature"),
    }
    if schema == DUAL_SCHEMA:
        properties["action_fragment_id"] = source
        properties["coverage"] = evidence("item")
        ordinary = properties["constraint_evidence"]["items"]
        channel = {**ordinary["properties"], "channel": {**label, "maxLength": 120}, "mode": {"type": "string", "enum": ["required", "forbidden"]}}
        linked = dict(channel, action_fragment_id=source)
        properties["constraint_evidence"]["items"] = {
            "anyOf": [
                ordinary,
                *[{"type": "object", "properties": shape, "additionalProperties": False, "required": list(shape)} for shape in (channel, linked)],
            ]
        }
        scoped = True
    if scoped:

        def objects(properties: dict, limit: int) -> dict:
            return {
                "type": "array",
                "maxItems": limit,
                "items": {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False},
            }

        if referenced:
            properties["subquestions"] = objects({"goal": label, "relation": label, witness: source, "constraints": properties["constraints"]}, 8)
            properties["requested_sources"] = objects(
                {"kind": label, "name": label, witness: (evidence("item")["items"]["properties"][witness] if schema == DUAL_SCHEMA else source)}, 64
            )
        else:
            properties["subquestions"] = objects({witness: source, "address_id": label, "constraint_evidence": evidence("constraint")}, 8)
            properties["source_conflicts"] = objects({"artifact_id": label, "task_" + witness: source, "required_source_quote": label}, 64)
    return {
        "type": "json_schema",
        "json_schema": {
            "name": schema.replace("-", "_"),
            "strict": True,
            "schema": {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False},
        },
    }


def _task_source_quote(task_text: str, quote: object) -> str:
    """Recover the original task excerpt when the encoder reflows whitespace."""
    if not isinstance(quote, str) or len(quote) > 2000 or not quote.strip():
        raise ValueError("ungrounded_situation_evidence")
    if quote in task_text:
        return quote
    # Escape every non-whitespace token. A separator may change form or
    # width, but cannot disappear or bridge omitted text.
    pattern = r"\s+".join(re.escape(token) for token in quote.split())
    if quote[0].isspace():
        pattern = r"\s" + pattern
    if quote[-1].isspace():
        pattern += r"\s"
    for match in re.finditer(pattern, task_text):
        if match.end() - match.start() <= 2000:
            return match.group()
    raise ValueError("ungrounded_situation_evidence")
