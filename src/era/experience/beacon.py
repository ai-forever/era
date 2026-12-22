"""Functional beacon retrieval for a structured task situation.

Read-time operations are deterministic and use accepted, versioned metadata.
They never infer new rules, dependencies or facts and never call a model.
Legacy retrieval remains in memory.slice_for when no situation is supplied.
"""

from __future__ import annotations
from collections.abc import Iterable, Mapping

import hashlib
import json
import math
import re
from ..storage.pg import Row
from .beacon_values import label as _label, labels as _labels, primitive as _primitive
from .observation import validate_bindings

from ..storage import database as db
from ..core.card_contract import predicate_result
from ..core.situation_fragments import CLAIM_POLICY, MATCH_FIELDS, SPAN_FIELDS, valid_span, valid_conflict_evidence, valid_constraint_span
from ..core.situation_schema import SITUATION_FRAGMENT_SCHEMA, DUAL_SCHEMA
from ..core.situation_fragments import DUAL_POLICY
from ..core.instruction_review import validate_review
from ..core.read_policy import SINGLE_POLICY
from ..core.channel_keys import publication_channels
from ..foundation.runtime_io import is_sha256
from ..foundation.task_fact_protocol import BATCH_FIELDS, ACTION_CONFIRMATIONS

SCHEMA = "beacon-v1"
OPS = {"eq", "ne", "in", "gte", "lte", "exists"}


def has_beacon(row: Mapping[str, object] | Row) -> bool:
    """Return whether an artifact row carries a nonempty beacon contract."""
    return "beacon_json" in row.keys() and row["beacon_json"] not in (None, "", "{}")


def validate_condition(value: dict, *, require_id: bool = False) -> dict:
    """Validate a fact predicate and return a normalized copy with its optional condition ID."""
    if not isinstance(value, dict) or set(value) - {"id", "fact", "op", "value"} or "fact" not in value or value.get("op") not in OPS:
        raise ValueError("invalid_beacon_condition")
    out = {"fact": _label(value["fact"]), "op": value["op"]}
    if require_id or "id" in value:
        out["id"] = _label(value.get("id"))
    if out["op"] == "exists":
        if "value" in value and value["value"] is not True:
            raise ValueError("invalid_exists_condition")
        out["value"] = True
    else:
        v = value.get("value")
        if out["op"] == "in":
            if not isinstance(v, list) or not v or len(v) > 64 or any(not _primitive(x) or x is None for x in v):
                raise ValueError("invalid_beacon_condition_value")
        elif v is None or not _primitive(v) or out["op"] in {"gte", "lte"} and type(v) not in (int, float):
            raise ValueError("invalid_beacon_condition_value")
        out["value"] = v
    return out


def evaluate_condition(condition: dict, facts: dict) -> dict:
    """Tri-state result. Missing/unknown facts never satisfy a prerequisite."""
    condition = validate_condition(condition)
    fact = condition["fact"]
    if fact not in facts or facts[fact] is None:
        return {"state": "unknown", "fact": fact, "reason": "missing_fact"}
    ok = predicate_result(condition, facts)
    if ok is None:
        return {"state": "unknown", "fact": fact, "reason": "incompatible_fact_type"}
    return {"state": "true" if ok else "false", "fact": fact}


def batch_action_allowed(pre: list[dict], facts: dict) -> bool:
    """Bind action-specific evidence to the exact identity, even after a signed change of object."""
    fields = {row["fact"] for row in pre}
    actions = fields & ACTION_CONFIRMATIONS
    keys = BATCH_FIELDS - {"batch.status"}
    if not actions and not fields.intersection(BATCH_FIELDS):
        return True
    numbers = [facts[k] for k in keys if facts.get(k) is not None]
    if any(type(n) not in (str, int) or not str(n).strip() for n in numbers) or len({str(n) for n in numbers}) > 1:
        return False
    status = facts.get("batch.status")
    if not actions:
        return status != "cancelled" or not fields.intersection(keys)
    if len(actions) != 1 or not fields.intersection(keys) or "batch.status" not in fields or not numbers:
        return False
    action = next(iter(actions))
    expected = "active" if action == "shipment.approved_serial" else "cancelled"
    return status == expected and type(facts.get(action)) is str and facts[action] == str(numbers[0])


def identified_preconditions(conditions: Iterable[dict]) -> list[dict]:
    """Copy conditions, assign IDs to repeated facts and reject duplicate resulting identifiers."""
    pre = [dict(c) for c in conditions]
    implicit = [c.get("id", c["fact"]) for c in pre]
    for index, cond in enumerate(pre):
        if "id" not in cond and implicit.count(cond["fact"]) > 1:
            cond["id"] = "condition-" + str(index) + "-" + _choice_id(cond)[:12]
    if len({c.get("id", c["fact"]) for c in pre}) != len(pre):
        raise ValueError("duplicate_beacon_precondition_id")
    return pre


def validate_metadata(value: object) -> dict:
    """Validate and normalize a beacon address, its preconditions, postconditions and dependencies."""
    if (
        not isinstance(value, dict)
        or value.get("schema") != SCHEMA
        or set(value) - {"schema", "address", "pre", "post", "dependencies", "coverage", "observations", "channel_evidence", "claim"}
    ):
        raise ValueError("invalid_beacon_metadata")
    address = value.get("address")
    if not isinstance(address, dict) or set(address) != {"goal", "relation", "constraints"}:
        raise ValueError("invalid_beacon_address")
    pre, post, dependencies = value.get("pre"), value.get("post"), value.get("dependencies")
    if (
        not isinstance(pre, list)
        or len(pre) > 64
        or not isinstance(post, list)
        or not post
        or len(post) > 64
        or not isinstance(dependencies, list)
        or len(dependencies) > 64
    ):
        raise ValueError("invalid_beacon_contract")
    constraints, channels = publication_channels(address["constraints"], value.get("channel_evidence"))
    out: dict = {
        "schema": SCHEMA,
        "address": {"goal": _label(address["goal"]), "relation": _label(address["relation"]), "constraints": _labels(constraints)},
        "pre": [validate_condition(c) for c in pre],
        "post": [validate_condition(c, require_id=True) for c in post],
        "dependencies": [],
        "coverage": _labels(value.get("coverage", [])),
    }
    if channels:
        out["channel_evidence"] = channels
    out["pre"] = identified_preconditions(out["pre"])
    if len({c["id"] for c in out["post"]}) != len(post):
        raise ValueError("duplicate_beacon_postcondition_id")
    seen = set()
    for item in dependencies:
        if (
            not isinstance(item, dict)
            or set(item) - {"artifact_id", "version", "satisfied_by"}
            or not isinstance(item.get("artifact_id"), str)
            or not item["artifact_id"].strip()
            or type(item.get("version")) is not int
            or item["version"] < 1
            or item["artifact_id"] in seen
        ):
            raise ValueError("invalid_beacon_dependency")
        seen.add(item["artifact_id"])
        dep = {"artifact_id": item["artifact_id"], "version": item["version"]}
        if "satisfied_by" in item:
            dep["satisfied_by"] = validate_condition(item["satisfied_by"])
        out["dependencies"].append(dep)
    if "claim" in value:
        from ..core.fact_binding import validate

        out["claim"] = validate(value["claim"], out["address"])
    if "observations" in value:
        out["observations"] = validate_bindings(value["observations"], out["pre"] + out["post"])
    return out


def _fact_keys(mapping: dict) -> dict:
    normalized = {}
    for key, value in mapping.items():
        name = _label(key)
        if name in normalized:
            raise ValueError("duplicate_normalized_fact")
        normalized[name] = value
    return normalized


def normalize_situation(value: dict) -> dict:
    """Validate the situation fields and normalize the facts used for route resolution."""
    if not isinstance(value, dict) or set(value) - {
        "goal",
        "relation",
        "constraints",
        "facts",
        "capabilities",
        "coverage",
        "allow_fallback",
        "fact_evidence",
        "batch_restriction",
        "unresolved_discriminators",
        "encoding_evidence",
        "selected_address",
        "route_choices",
        "subquestions",
        "source_conflicts",
    }:
        raise ValueError("invalid_beacon_situation")
    facts = value.get("facts", {})
    if not isinstance(facts, dict) or len(facts) > 256 or any(not _primitive(v) for v in facts.values()):
        raise ValueError("invalid_beacon_facts")
    facts = _fact_keys(facts)
    evidence = value.get("fact_evidence", {})
    if not isinstance(evidence, dict):
        raise ValueError("invalid_fact_evidence")
    evidence = _fact_keys(evidence)
    if set(evidence) - set(facts):
        raise ValueError("invalid_fact_evidence")
    for fact, proof in evidence.items():
        if (
            not isinstance(proof, dict)
            or set(proof) != {"receipt", "observed_at", "expires_at", "adapter_policy"}
            or type(proof["observed_at"]) not in (int, float)
            or not math.isfinite(proof["observed_at"])
            or type(proof["expires_at"]) not in (int, float)
            or not math.isfinite(proof["expires_at"])
            or proof["observed_at"] > proof["expires_at"]
            or not isinstance(proof["adapter_policy"], str)
            or not proof["adapter_policy"].strip()
        ):
            raise ValueError("invalid_fact_evidence")
        _validate_receipt(proof["receipt"])
        if db.now() < proof["observed_at"] or db.now() > proof["expires_at"]:
            facts[fact] = None
    if type(value.get("allow_fallback", True)) is not bool:
        raise ValueError("invalid_beacon_fallback_flag")
    result = {
        "goal": _label(value["goal"]) if value.get("goal") else "",
        "relation": _label(value["relation"]) if value.get("relation") else "",
        "constraints": _labels(value.get("constraints", [])),
        "facts": facts,
        "capabilities": _labels(value.get("capabilities", [])),
        "coverage": _labels(value.get("coverage", [])),
        "fact_evidence": json.loads(json.dumps(evidence)),
        "allow_fallback": value.get("allow_fallback", True),
    }
    if "batch_restriction" in value:
        from ..core.batch_policy import REASONS

        if not isinstance(value["batch_restriction"], str) or value["batch_restriction"] not in REASONS:
            raise ValueError("invalid_batch_restriction")
        result["batch_restriction"] = value["batch_restriction"]
    if "selected_address" in value:
        if not is_sha256(value["selected_address"]):
            raise ValueError("invalid_selected_address")
        result["selected_address"] = value["selected_address"]
    if "route_choices" in value:
        choices = value["route_choices"]
        if (
            not isinstance(choices, dict)
            or len(choices) > 9
            or any(not isinstance(s, str) or not re.fullmatch(r"[a-f0-9]{64}", s) for pair in choices.items() for s in pair)
        ):
            raise ValueError("invalid_route_choices")
        result["route_choices"] = dict(choices)
    proof = value.get("encoding_evidence")
    referenced = isinstance(proof, dict) and proof.get("schema") in (SITUATION_FRAGMENT_SCHEMA, DUAL_SCHEMA)
    witness_fields = SPAN_FIELDS if referenced else frozenset({"source_quote"})
    if "subquestions" in value:
        parts = value["subquestions"]
        if not isinstance(parts, list) or len(parts) > 8:
            raise ValueError("invalid_situation_subquestions")
        result["subquestions"] = []
        for part in parts:
            if (
                not isinstance(part, dict)
                or set(part) != {"goal", "relation", "constraints"} | witness_fields
                or (referenced and not valid_span(part, proof))
                or not isinstance(part["source_quote"], str)
                or not part["source_quote"].strip()
                or len(part["source_quote"]) > 2000
            ):
                raise ValueError("invalid_situation_subquestion")
            result["subquestions"].append(
                {
                    "goal": _label(part["goal"]),
                    "relation": _label(part["relation"]),
                    "constraints": _labels(part["constraints"]),
                    **{k: part[k] for k in witness_fields},
                }
            )
    if "source_conflicts" in value:
        conflicts = value["source_conflicts"]
        if (
            not isinstance(conflicts, dict)
            or len(conflicts) > 64
            or any(not isinstance(aid, str) or not aid or type(version) is not int or version < 1 for aid, version in conflicts.items())
        ):
            raise ValueError("invalid_situation_source_conflicts")
        result["source_conflicts"] = dict(conflicts)
    # Decision uncertainty is independent of native fact leases. Refresh and
    # expiry preserve it; an observation cannot silently choose a user policy.
    if "unresolved_discriminators" in value:
        rows = value["unresolved_discriminators"]
        if (
            not isinstance(rows, list)
            or len(rows) > 64
            or any(
                not isinstance(row, dict)
                or set(row) != {"feature"} | witness_fields
                or (referenced and not valid_span(row, proof))
                or not isinstance(row["source_quote"], str)
                or not row["source_quote"].strip()
                or len(row["source_quote"]) > 2000
                for row in rows
            )
        ):
            raise ValueError("invalid_unresolved_discriminators")
        normalized = [{"feature": _label(row["feature"]), **{k: row[k] for k in witness_fields}} for row in rows]
        if len({row["feature"] for row in normalized}) != len(normalized):
            raise ValueError("duplicate_unresolved_discriminator")
        result["unresolved_discriminators"] = sorted(normalized, key=lambda row: row["feature"])
    if "encoding_evidence" in value:
        proof = value["encoding_evidence"]
        keys = {"schema", "task_sha256", "constraint_evidence"}
        if referenced:
            keys.add("scope_sha256")
            keys.add("claim_policy")
            dual = proof.get("schema") == DUAL_SCHEMA
            if dual:
                keys.add("review")
            if proof.get("claim_policy") not in ((DUAL_POLICY, SINGLE_POLICY) if dual else (CLAIM_POLICY,)):
                raise ValueError("invalid_situation_claim_policy")
            if "source_conflict_evidence" in proof:
                keys.add("source_conflict_evidence")
            if not isinstance(proof.get("scope_sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", proof["scope_sha256"]):
                raise ValueError("invalid_situation_encoding_scope")
            if not valid_conflict_evidence(proof, result.get("source_conflicts", {})):
                raise ValueError("invalid_situation_conflict_evidence")
        if (
            not isinstance(proof, dict)
            or set(proof) != keys
            or (not referenced and proof["schema"] != "beacon-situation-encoding-v2")
            or not is_sha256(proof["task_sha256"])
            or not isinstance(proof["constraint_evidence"], list)
            or len(proof["constraint_evidence"]) > 64
        ):
            raise ValueError("invalid_situation_encoding_evidence")
        constraint_fields = {"constraint"} | witness_fields
        if referenced:
            constraint_fields |= MATCH_FIELDS
        for row in proof["constraint_evidence"]:
            if (
                not isinstance(row, dict)
                or set(row) != constraint_fields
                or (referenced and not valid_constraint_span(row, proof))
                or not isinstance(row["source_quote"], str)
                or not row["source_quote"].strip()
                or len(row["source_quote"]) > 2000
                or _label(row["constraint"]) not in result["constraints"]
            ):
                raise ValueError("invalid_situation_encoding_evidence")
        result["encoding_evidence"] = json.loads(json.dumps(proof))
        if proof["schema"] == DUAL_SCHEMA:
            validate_review(result)
    return result


def _validate_receipt(receipt: object) -> None:
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {"namespace", "event_id", "sha256"}
        or any(not isinstance(receipt[k], str) or not receipt[k].strip() for k in receipt)
        or not is_sha256(receipt["sha256"])
    ):
        raise ValueError("invalid_observation_receipt")


def _address_key(address: dict) -> str:
    return json.dumps(address, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _choice_id(address: dict) -> str:
    return hashlib.sha256(_address_key(address).encode("utf-8")).hexdigest()
