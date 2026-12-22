"""Establish unknown card preconditions from the trusted task text."""

from __future__ import annotations

import json

from era.core.task_facts import TaskFactError as TaskFactError, missing_facts, normalize_conditions
from era.storage import database as db

from . import weights
from .beacon import validate_metadata


def blocked_conditions(trace: dict) -> list[dict]:
    """The accepted preconditions of the blocked cards that nothing has established yet."""
    blocked = missing_facts(trace)
    if not blocked:
        return []
    conditions: list[dict] = []
    for row in db.memory_rows().active_addresses(weights.effective_time()):
        if row["id"] not in blocked:
            continue
        try:
            meta = validate_metadata(json.loads(row["beacon_json"]))
        except (ValueError, TypeError, KeyError):
            continue
        conditions.extend(condition for condition in meta["pre"] if condition["fact"] in blocked[row["id"]])
    return normalize_conditions(conditions)


def ground_task_facts(task_text: str, task_scope: str, conditions: list[dict]) -> list[dict]:
    """Keep the text-only helper on the same pair of readers as ordinary issuance."""
    from .semantic_reading import establish

    if not normalize_conditions(conditions):
        return []
    return establish(task_text, task_scope, conditions, batch_policy="semantic", field_policy="semantic")["facts"]
