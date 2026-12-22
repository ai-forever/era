"""Read and update the database-backed settings and validate supported values."""

from __future__ import annotations

import math
from ..foundation import config
from ..storage import database as db

DEFAULTS = {
    "PROVEN_MIN_CLOSED_OK": config.PROVEN_MIN_CLOSED_OK,
    "CANON_MIN_CLOSED_OK": config.CANON_MIN_CLOSED_OK,
    "CANON_MIN_DISTINCT_BORROWERS": config.CANON_MIN_DISTINCT_BORROWERS,
    "BORROW_TTL_HOURS": config.BORROW_TTL_HOURS,
    "SLICE_DEFAULT_BUDGET": config.SLICE_DEFAULT_BUDGET,
    "SLICE_MAX_BUDGET": config.SLICE_MAX_BUDGET,
    "POLYGON_CAP_PER_CLASS": 20,
    "POLYGON_REGRESS_TOLERANCE": config.POLYGON_REGRESS_TOLERANCE,
    "POLYGON_RUNS": 2,  # Exam runs before a deciding run if results disagree.
    "EXAM_TASK_LIMIT": 8,  # Number of tasks in the generation exam.
    "KNOWLEDGE_WINDOW_DAYS": config.KNOWLEDGE_WINDOW_DAYS,
    "KNOWLEDGE_DECAY_DAYS": config.KNOWLEDGE_DECAY_DAYS,
    "PRACTICE_FAILURE_WEIGHT": 2.0,
    "W_AUTHOR": config.W_AUTHOR,
    "W_UTILITY": config.W_UTILITY,
    "W_STRUCT": config.W_STRUCT,
    "W_FLOOR": config.W_FLOOR,
    "EXECUTOR_MAX_STEPS": 8,
    "SLICE_BUDGET_TOKENS": 6000,
    "HEARTBEAT_MIN_INTERVAL_MIN": 30,
    "HEARTBEAT_MAX_GENERATIONS": 2,
    "REBUILD_AFTER_CLOSED": 5,
    "HARNESS_EVOLVE_AFTER_FAILS": 3,
    "MINDSET_PROPOSE_AFTER_EVENTS": 200,
    "POPULATION_LIMIT": config.POPULATION_LIMIT_DEFAULT,
    "ROUTING_MIN_OBSERVATIONS": 3,  # Count only eligible learning outcomes when evaluating weakening.
}


def get(key: str) -> float:
    """Read the validated setting or its default value."""
    if key not in DEFAULTS:
        raise KeyError(f"Unknown setting: {key}. Available settings: {sorted(DEFAULTS)}")
    value = db.owner_profile().setting(key)
    return _effective(key, value)[0] if value is not None else float(DEFAULTS[key])


def get_int(key: str) -> int:
    """Read the setting as an integer."""
    return int(get(key))


_INTEGER_KEYS = {
    "PROVEN_MIN_CLOSED_OK",
    "CANON_MIN_CLOSED_OK",
    "CANON_MIN_DISTINCT_BORROWERS",
    "SLICE_DEFAULT_BUDGET",
    "SLICE_MAX_BUDGET",
    "POLYGON_CAP_PER_CLASS",
    "POLYGON_RUNS",
    "EXAM_TASK_LIMIT",
    "KNOWLEDGE_WINDOW_DAYS",
    "EXECUTOR_MAX_STEPS",
    "SLICE_BUDGET_TOKENS",
    "HEARTBEAT_MAX_GENERATIONS",
    "REBUILD_AFTER_CLOSED",
    "HARNESS_EVOLVE_AFTER_FAILS",
    "MINDSET_PROPOSE_AFTER_EVENTS",
    "POPULATION_LIMIT",
    "ROUTING_MIN_OBSERVATIONS",
}


def _validated(key: str, value: str | int | float) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("nonfinite_setting")
    if key in _INTEGER_KEYS and not value.is_integer():
        raise ValueError(key + " requires an integer")
    if key == "PRACTICE_FAILURE_WEIGHT" and value <= 1:
        raise ValueError("PRACTICE_FAILURE_WEIGHT must be greater than one")
    if key == "POLYGON_RUNS" and value < 1:
        raise ValueError("POLYGON_RUNS requires a positive integer")
    if key == "KNOWLEDGE_DECAY_DAYS" and value <= 0:
        raise ValueError("KNOWLEDGE_DECAY_DAYS must be finite and positive")
    if key == "ROUTING_MIN_OBSERVATIONS" and value < 1:
        raise ValueError("ROUTING_MIN_OBSERVATIONS requires a positive integer")
    if key == "POPULATION_LIMIT" and value < 0:
        raise ValueError("POPULATION_LIMIT requires a finite nonnegative integer")
    if value < 0:
        raise ValueError("Value must be nonnegative")
    return value


def _effective(key: str, stored: str | int | float | None) -> tuple[float, bool]:
    if stored is None:
        return float(DEFAULTS[key]), False
    try:
        return _validated(key, stored), True
    except (TypeError, ValueError, OverflowError):
        return float(DEFAULTS[key]), False


def set_(key: str, value: float) -> dict:
    """Validate and persist the setting and return the change receipt."""
    if key not in DEFAULTS:
        raise KeyError(f"Unknown setting: {key}. Available settings: {sorted(DEFAULTS)}")
    value = _validated(key, value)
    with db.independent_transaction(atomic_stage=True):
        db.commit_independent_write("set_setting", (key, value))
        db.log("настройка.изменена", key, {"value": value})
    return {"key": key, "value": value, "default": DEFAULTS[key]}


def reset(key: str) -> dict:
    """Restore the default and return the previous value."""
    if key not in DEFAULTS:
        raise KeyError(key)
    with db.independent_transaction(atomic_stage=True):
        previous = get(key)
        changed = db.commit_independent_write("reset_setting", (key,))
        if changed:
            db.log("настройка.сброшена", key, {"previous": previous, "value": DEFAULTS[key]})
    return {"key": key, "value": DEFAULTS.get(key), "reset": True}


def view() -> dict:
    """List configured and default values of known settings."""
    over = db.owner_profile().settings()
    result = {}
    for key, default in DEFAULTS.items():
        value, valid = _effective(key, over[key]) if key in over else (default, False)
        entry = {"value": value, "default": default, "overridden": valid}
        if key in over and not valid:
            entry["invalid_override"] = True
        result[key] = entry
    return result
