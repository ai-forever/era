"""Reviewed observation bindings; deterministic projections of trusted reads.

The worker selects an existing binding, never the fact, value, program, or
evidence. Bindings are part of an accepted version's beacon contract. Adapters
must obtain the source directly and return an immutable receipt. Arbitrary
stdout, a model assertion, and matching words are not observation evidence.
"""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from ..foundation.runtime_io import canonical
from .beacon_values import label as _label, primitive as _primitive

POLICY = "era-observation-v1"


def selector(value: list[str | int]) -> list[str | int]:
    """Validate a bounded sequence of JSON field names and list indexes."""
    if (
        not isinstance(value, list)
        or len(value) > 16
        or any(not (type(x) is int and 0 <= x < 100000 or isinstance(x, str) and 0 < len(x) <= 120) for x in value)
    ):
        raise ValueError("invalid_observation_selector")
    return list(value)


def at(value: dict | list | str | int | float | bool | None, path: list[str | int]) -> dict | list | str | int | float | bool | None:
    """Follow a validated selector and reject an absent field or out-of-range index."""
    for part in selector(path):
        if type(part) is int and isinstance(value, list) and part < len(value):
            value = value[part]
        elif isinstance(part, str) and isinstance(value, dict) and part in value:
            value = value[part]
        else:
            raise ValueError("observation_selector_unavailable")
    return value


def validate_binding(value: dict) -> dict:
    """Validate a fact’s observation source, selector, predicate and permitted lifetime."""
    required = {"fact", "source", "selector", "predicate", "ttl_seconds"}
    if (
        not isinstance(value, dict)
        or not required <= set(value)
        or set(value) - required - {"total_selector", "offset_selector"}
        or value["predicate"] not in {"scalar", "count", "complete_collection"}
        or type(value["ttl_seconds"]) is not int
        or not 1 <= value["ttl_seconds"] <= 60
    ):
        raise ValueError("invalid_observation_binding")
    source = value["source"]
    if not isinstance(source, dict):
        raise ValueError("invalid_observation_source")
    if source.get("kind") == "resource_json":
        path = source.get("path")
        if (
            set(source) != {"kind", "path"}
            or not isinstance(path, str)
            or not path
            or len(path) > 500
            or "\\" in path
            or "\x00" in path
            or PurePosixPath(path).is_absolute()
            or any(x in {"", ".", "..", ".git"} for x in path.split("/"))
        ):
            raise ValueError("invalid_observation_resource_path")
    elif source.get("kind") == "public_query":
        if (
            set(source) != {"kind", "app", "operation", "arguments"}
            or any(not isinstance(source[k], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", source[k]) for k in ("app", "operation"))
            or not isinstance(source["arguments"], dict)
            or len(source["arguments"]) > 32
        ):
            raise ValueError("invalid_observation_public_query")
        for key, parameter in source["arguments"].items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", key) or not isinstance(parameter, dict):
                raise ValueError("invalid_observation_query_argument")
            if set(parameter) == {"literal"}:
                if not _primitive(parameter["literal"]) or isinstance(parameter["literal"], str) and len(parameter["literal"]) > 4000:
                    raise ValueError("invalid_observation_literal")
            elif set(parameter) == {"public_ref"}:
                selector(parameter["public_ref"])
            else:
                raise ValueError("invalid_observation_parameter_binding")
    else:
        raise ValueError("unsupported_observation_source")
    out = json.loads(canonical(value))
    out["fact"] = _label(value["fact"])
    out["selector"] = selector(value["selector"])
    if value["predicate"] == "complete_collection":
        if set(value) != required | {"total_selector", "offset_selector"}:
            raise ValueError("collection_completeness_requires_total_and_offset")
        out["total_selector"] = selector(value["total_selector"])
        out["offset_selector"] = selector(value["offset_selector"])
    elif set(value) != required:
        raise ValueError("unexpected_observation_selector")
    return out


def project(binding: dict, source_value: dict | list | str | int | float | bool | None) -> str | int | float | bool | None:
    """No inference: missing/malformed witnesses fail closed as unknown."""
    binding = validate_binding(binding)
    value = at(source_value, binding["selector"])
    if binding["predicate"] == "scalar":
        if not isinstance(value, (str, int, float)) or not _primitive(value):
            raise ValueError("observation_not_scalar")
        return value
    if not isinstance(value, list):
        raise ValueError("observation_not_collection")
    if binding["predicate"] == "count":
        return len(value)
    total = at(source_value, binding["total_selector"])
    offset = at(source_value, binding["offset_selector"])
    if type(total) is not int or total < 0 or type(offset) is not int or offset < 0:
        raise ValueError("invalid_collection_completeness_witness")
    return offset == 0 and len(value) == total


def validate_bindings(values: list[dict], conditions: list[dict]) -> list[dict]:
    """Reject duplicate fact bindings and bindings for undeclared conditions."""
    if not isinstance(values, list) or len(values) > 32:
        raise ValueError("invalid_observation_bindings")
    out = [validate_binding(value) for value in values]
    facts = {c["fact"] for c in conditions}
    if any(b["fact"] not in facts for b in out) or len({b["fact"] for b in out}) != len(out):
        raise ValueError("observation_requires_unique_declared_fact")
    return out
