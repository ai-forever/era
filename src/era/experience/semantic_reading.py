"""Independent model interpretations, with a single frozen projection for all candidates."""

from __future__ import annotations

from ..core import entity_facts, semantic_decision, semantic_fields
from ..core.situation_fragments import TaskFragments
from ..core.task_facts import normalize_conditions
from ..foundation.runtime_io import digest
from ..foundation.semantic_protocol import DECLARED_PREFIX
from ..foundation.task_fact_protocol import ACTION_CONFIRMATIONS, BATCH_FIELDS
from ..models import llm


def _integer_fields(conditions: list[dict]) -> list[str]:
    # Only for legacy numeric IDs. Never include these hints in either model's input.
    types: dict[str, set[type]] = {}
    for c in conditions:
        if c["op"] == "exists" or c["fact"].startswith(DECLARED_PREFIX):
            continue
        v = c["value"]
        types.setdefault(c["fact"], set()).update(type(x) for x in (v if isinstance(v, list) else [v]))
    return sorted(k for k, t in types.items() if t == {int})


def _read(f: TaskFragments, fields: list[str], domain: str, conditions: list[dict]) -> dict:
    reading: dict = dict(
        domain=domain,
        fields=fields,
        policy=semantic_decision.POLICY,
        text=f.task_sha256,
        scope=f.scope_sha256,
        integer_fields=_integer_fields([c for c in conditions if c["fact"] in fields]),
    )
    for independent in (False, True):
        if domain == "batch":
            system, user = entity_facts.build_entity_request(f, independent=independent)
            fmt = entity_facts.entity_format()
        else:
            system, user = semantic_fields.build_request(f, fields, independent=independent)
            fmt = semantic_fields.response_format()
        # Never pass another reader's answer, candidate metadata or desired values.
        role: llm.ModelRole = "verifier" if independent else "fa"
        reading[role + "_request"] = digest([system, user, fmt])
        reading[role] = llm.ask_role_json(role, "fast", system, user, repair_json=False, response_format=fmt)
    return reading


def establish(text: str, scope: str, conditions: list[dict], *, batch_policy: str, field_policy: str) -> dict:
    """Collect independently verified task facts. Unsupported fields require host evidence."""
    conditions = normalize_conditions(conditions)
    f = TaskFragments(text, scope)
    requested = {c["fact"] for c in conditions} - ACTION_CONFIRMATIONS
    batch = sorted(requested & BATCH_FIELDS)
    if batch and "batch.status" not in batch:
        # Remember a cancellation even if the only card asked for its number.
        batch = sorted([*batch, "batch.status"])
    other = sorted(requested - BATCH_FIELDS)
    # Older owners spell the text policy "fields". Both spellings require two
    # readings. A host-only or unrecognised policy does not dispatch a reader.
    groups = {
        "batch": batch if batch_policy in ("semantic", "fields") else [],
        "fields": semantic_fields.eligible_fields(other) if field_policy in ("semantic", "fields") else [],
    }
    result: dict = {"facts": [], "readings": {}, "decisions": {c["fact"]: "host_required" for c in conditions}}
    for domain, fields in groups.items():
        if not fields:
            continue
        try:
            record = _read(f, fields, domain, conditions)
            result["readings"][domain] = record
            entries, outcomes = semantic_decision.decide(f, record)
        except (ValueError, TypeError, KeyError, IndexError, OverflowError):
            result["decisions"].update(dict.fromkeys(fields, "invalid_reading"))
            continue
        result["facts"].extend(entries)
        result["decisions"].update(outcomes)
    return result
