"""Structural limits for selection evidence and unknown task facts."""

from __future__ import annotations

import json

from ..foundation.task_fact_protocol import MAX_CONDITIONS, MAX_FACT_NAME, TASK_TEXT_POLICY as TASK_TEXT_POLICY

TASK_FACT_TTL_S = 60 * 60


class TaskFactError(ValueError):
    """The model answer did not follow the task-fact protocol. Nothing is accepted from it."""


def missing_facts(trace: object) -> dict[str, list[str]]:
    """Facts that blocked a card only because nothing established them, by artifact ID."""
    blocked: dict[str, list[str]] = {}
    rejections = trace.get("precondition_rejections") if isinstance(trace, dict) else None
    resolution = trace.get("resolution") if isinstance(trace, dict) else None
    addressed = set((resolution or {}).get("artifact_ids", []))
    if resolution and isinstance(trace, dict):
        addressed.update(d["artifact_id"] for d in trace.get("unmet_dependencies", []) if d.get("root") in addressed)
    for artifact, rows in (rejections or {}).items():
        if resolution is not None and (
            artifact not in addressed
            or any(not isinstance(row, dict) or row.get("reason") != "semantic_precondition" or row.get("detail") != "missing_fact" for row in rows)
        ):
            continue
        facts = sorted({row["fact"] for row in rows if isinstance(row, dict) and row.get("detail") == "missing_fact" and isinstance(row.get("fact"), str)})
        if facts:
            blocked[artifact] = facts
    return blocked


def _fact_name(value: object) -> bool:
    """Fact names are free labels written by the card encoder, for example "order amount"."""
    return isinstance(value, str) and 0 < len(value) <= MAX_FACT_NAME and value == value.strip() and value.isprintable()


def normalize_conditions(conditions: object) -> list[dict]:
    """Keep a bounded, unique list of (fact, op, value) conditions."""
    if not isinstance(conditions, list):
        raise TaskFactError("invalid_task_fact_conditions")
    seen: set[str] = set()
    result: list[dict] = []
    for condition in conditions:
        if not isinstance(condition, dict) or not _fact_name(condition.get("fact")):
            raise TaskFactError("invalid_task_fact_conditions")
        entry = {"fact": condition["fact"], "op": condition.get("op"), "value": condition.get("value")}
        key = json.dumps(entry, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            if len(result) >= MAX_CONDITIONS:
                raise TaskFactError("invalid_task_fact_conditions")
            result.append(entry)
    return result
