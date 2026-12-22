"""Measure the memory's transfer, retrieval and application signals from stored evidence."""

from __future__ import annotations

import re
from collections import defaultdict

from ..storage import database as db
from ..storage.pg import Row


def llm_usage(*, since: float | None = None, task_id: str = "", execution_id: str = "", operation_id: str = "", borrow_id: str = "", phase: str = "") -> dict:
    """Authoritative model usage; unknown prices stay unknown.

    The legacy projection overlaps this ledger and must not be added to it.
    Unknown token counts are reported and charged their admission reservation
    for budgeting; that reserve is not a claim about provider tokenization.
    """

    def summarize(rows: list[Row]) -> dict:
        unknown_cost_n = sum(row["cost_usd"] is None for row in rows)
        known_cost = sum(row["cost_usd"] or 0.0 for row in rows)
        prompt = sum(row["prompt_tokens"] or 0 for row in rows)
        completion = sum(row["completion_tokens"] or 0 for row in rows)
        from ..foundation.callcontext import token_charge

        amounts = [
            token_charge(row["token_reservation"], row["prompt_tokens"], row["completion_tokens"], row.get("total_tokens"), bool(row.get("usage_invalid")))
            for row in map(dict, rows)
        ]
        unknown_tokens_n = sum(amount[2] for amount in amounts)
        budget_tokens = sum(amount[0] for amount in amounts)
        return {
            "calls": len(rows),
            "attempts": len(rows),
            "logical_calls": len({r["call_id"] for r in rows}),
            "cost_usd": None if unknown_cost_n else known_cost,
            "known_cost_usd": known_cost,
            "unknown_cost_n": unknown_cost_n,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "tokens": budget_tokens,
            "known_tokens": sum(amount[1] for amount in amounts),
            "unknown_tokens_n": unknown_tokens_n,
            "transport_loss_n": sum(bool(r["net_loss"]) for r in rows),
            "unfinished_attempts": sum(r["status"] == "started" for r in rows),
        }

    rows = db.usage_records().model_attempts(since, task_id, execution_id, operation_id, borrow_id, phase)
    result = summarize(rows)
    result["source"] = "llm_attempts"
    purposes = defaultdict(list)
    for row in rows:
        purpose = row["purpose"]
        # A role dispatch purpose ends in a unique attempt ID and has no
        # reliable role attribution; keep those together per operation.
        dispatch = re.fullmatch(r"(era-operation:[0-9a-f]{64}):role:attempt_[0-9a-f]{32}", purpose)
        purposes[dispatch.group(1) if dispatch else purpose].append(row)
    result["by_purpose"] = {key: summarize(value) for key, value in purposes.items()}
    return result


def compute() -> dict:
    """Read current memory size, borrowing activity, and model usage."""
    from .memory import READABLE

    artifacts, borrows = db.usage_records().counts(READABLE)
    return {
        "artifacts": artifacts[0],
        "active_artifacts": artifacts[2],
        "nonretired_artifacts": artifacts[1],
        "status_readable_artifacts": artifacts[2],
        "borrows": borrows[0],
        "closed_borrows": borrows[1],
        "model_usage": llm_usage(),
    }
