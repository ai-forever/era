"""Evaluate the fact gate only. No ranking, borrowing, publication or delivery."""

from __future__ import annotations

import json

from ..foundation.task_fact_protocol import BATCH_FIELDS
from ..storage import database as db
from . import memory, weights
from .beacon import evaluate_condition, validate_metadata

ACTIONS = {"lookup": None, "ship": "active", "handle_cancellation": "cancelled"}
HOST_FIELD = {"ship": "shipment.approved_serial", "handle_cancellation": "cancellation.approved_serial"}


def candidates(trace: dict, contracts: dict[str, dict]) -> list[dict]:
    """Bind actions only to explicit owner mappings of addressed, currently readable versions."""
    resolution = trace.get("resolution") or {}
    addressed = set(resolution.get("artifact_ids", []))
    result = []
    for row in db.memory_rows().active_addresses(weights.effective_time()):
        aid = row["id"]
        if aid not in addressed or row["status"] not in memory.READABLE:
            continue
        meta = validate_metadata(json.loads(row["beacon_json"]))
        if not any(c["fact"] in BATCH_FIELDS for c in meta["pre"]):
            continue
        contract = contracts.get(aid)
        action = None
        if contract is not None:
            if (
                not isinstance(contract, dict)
                or set(contract) != {"version", "action"}
                or type(contract["version"]) is not int
                or contract["version"] != row["version"]
                or not isinstance(contract["action"], str)
                or contract["action"] not in ACTIONS
            ):
                raise ValueError("invalid_batch_contract")
            action = contract["action"]
        result.append({"id": aid, "version": row["version"], "pre": meta["pre"], "action": action, "dependency_count": len(meta["dependencies"])})
    return sorted(result, key=lambda r: r["id"])


def _check(rule: dict, facts: dict[str, dict], context: dict) -> dict:
    key = rule["fact"]
    if key not in BATCH_FIELDS:
        return {**evaluate_condition(rule, context), "source": "context", "claims": []}
    name = "batch.status" if key == "batch.status" else "batch.serial"
    cell = facts.get(name)
    if not cell or cell["state"] != "known":
        return {"fact": key, "state": "unknown", "reason": cell["reason"] if cell else "missing_fact", "claims": cell["claims"] if cell else []}
    condition = dict(rule)
    if condition["op"] not in ("eq", "ne", "in", "exists"):
        return {"fact": key, "state": "unknown", "reason": "unsupported_operator", "claims": cell["claims"]}
    if condition["op"] != "exists":
        many = condition["op"] == "in"
        values = condition["value"] if many else [condition["value"]]
        if not all(type(v) in (str, int) for v in values):
            return {"fact": key, "state": "unknown", "reason": "invalid_identifier_type", "claims": cell["claims"]}
        condition["value"] = [str(v) for v in values] if many else str(values[0])
    tested = evaluate_condition(condition, {key: cell["value"]})
    return {"reason": "comparison", **tested, "claims": cell["claims"], "source": "text"}


def evaluate_cards(projection: dict, cards: list[dict], *, context: dict, host: dict, require_host: bool = True) -> list[dict]:
    """Explain one shared projection. Even a true fact decision is never a grant or delivery."""
    target = projection["target"]
    facts = {c["field"]: c for c in projection["facts"] if c["entity"] == target}
    serial = facts.get("batch.serial", {})
    status = facts.get("batch.status", {})
    result = []
    for card in cards:
        checks = [_check(c, facts, context) for c in card["pre"]]
        action = card["action"]
        if action not in ACTIONS:
            checks.append({"state": "unknown", "reason": "action_contract_required"})
        if not target:
            checks.append({"state": "unknown", "reason": "batch_target_required"})
        elif serial.get("state") != "known":
            checks.append({"state": "unknown", "reason": "batch_identity_required"})
        for name in sorted(BATCH_FIELDS.intersection(host)):
            current = host[name]
            if type(current) is not str and (type(current) is not int or name == "batch.status"):
                checks.append({"state": "unknown", "reason": "invalid_host_value", "fact": name})
                continue
            compared = _check({"fact": name, "op": "eq", "value": current}, facts, {})
            checks.append({**compared, "source": "host", "reason": "current_host_binding"})
        if action in HOST_FIELD:
            checks.append(_check({"fact": "batch.status", "op": "eq", "value": ACTIONS[action]}, facts, context))
            if require_host:
                # A single verified action-specific observation identifies the authorized batch.
                key = HOST_FIELD[action]
                proof = host.get(key)
                state = "unknown" if not isinstance(proof, str) or serial.get("state") != "known" else "true" if proof == serial["value"] else "false"
                checks.append({"state": state, "reason": "action_observation", "source": "host", "fact": key})
        elif action == "lookup" and status:
            # Informational lookup tests the current usable assignment, never grants shipment.
            if status.get("reason") == "negated" and status.get("excluded") == ["cancelled"]:
                checks.append({"fact": "batch.status", "state": "true", "reason": "cancellation_excluded_for_lookup", "claims": status["claims"]})
            else:
                checks.append(_check({"fact": "batch.status", "op": "eq", "value": "active"}, facts, context))
        states = {c["state"] for c in checks}
        state = "false" if "false" in states else "unknown" if "unknown" in states else "true"
        result.append({"id": card["id"], "version": card["version"], "action": action, "entity": target, "state": state, "checks": checks})
    return result
