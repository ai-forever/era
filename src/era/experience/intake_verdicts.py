"""Validate FA field verdicts identically before publication and during owner recall."""

from __future__ import annotations

import re

from ..core import worker_report
from ..foundation.autonomy_journal import cleaned
from ..foundation.runtime_io import digest

FIELDS = ("type", "status", *worker_report.POSITIVE_FIELDS)
REASONS = ("ok", "missing", "unclear", "unsupported", "inconsistent", "negative")


def safe(value: dict) -> dict:
    """Apply the same data-only projection on the call and on its recorded decision."""

    def redact(item: object) -> object:
        if isinstance(item, str):
            return re.sub(r"""(?i)(password|api[_-]?key|secret|access[_-]?token|authorization)["']?\s*[:=]\s*["']?[^,;\s"']+""", "[redacted]", item)
        if isinstance(item, dict):
            return {k: redact(v) for k, v in item.items()}
        if isinstance(item, list):
            return [redact(v) for v in item]
        return item

    return {k: redact(v) for k, v in cleaned(value).items()}


class Invalid(ValueError):
    """Retry malformed FA output only. Never retry a substantive decision."""


def require(ok: object, message: str) -> None:
    """Report invalid fields as a schema error, never a new judgement."""
    if not ok:
        raise Invalid(message)


def checked_questions(answer: dict, issues: list[dict[str, str]]) -> list[dict]:
    """Validate one verdict per field of each current item in source order."""
    rows = answer.get("items")
    require(set(answer) == {"items"} and isinstance(rows, list) and len(rows) == len(issues), "Review every current item exactly once.")
    questions = []
    for i, row in enumerate(answer["items"]):
        require(
            isinstance(row, dict) and set(row) == {"item", *FIELDS} and type(row["item"]) is int and row["item"] == i,
            f"Use item {i} and include each required field.",
        )
        for field in FIELDS:
            pair = row[field]
            hint = f"Return reason and question for item {i} field {field}."
            require(isinstance(pair, dict) and set(pair) == {"reason", "question"}, hint)
            reason, question = pair["reason"], pair["question"]
            require(reason in REASONS and isinstance(question, str), hint)
            if field in issues[i]:
                require(reason == issues[i][field], f"Item {i} field {field} requires reason {issues[i][field]} and a specific question.")
            if reason == "ok":
                require(question == "", hint)
            else:
                require(bool(question.strip()), hint)
                questions.append(dict(item=i, field=field, reason=reason, question=question.strip()))
    return questions


def decision_state(questions: list[dict]) -> str:
    """Preserve the aggregate state even when individual host observations can stand alone."""
    if any(q["reason"] == "negative" for q in questions):
        return "rejected"
    return "clarification_required" if questions else "ready"


def catalog_report_sha256(report: dict) -> str:
    """Keep the v2 binding distinguishable even if a stored decision is removed."""
    return digest({"domain": "signed_host_catalog_v2", "report": report})


def catalog_clear_positions(review: dict, report: dict) -> list[int]:
    """Replay the complete host-only field review. No worker decision is split."""
    answer = review["catalog_decision_v2"]
    if not isinstance(answer, dict) or safe(answer) != answer or digest(answer) != review["decision_sha256"]:
        raise ValueError("catalog_review_mismatch")
    items = report["positive_experience"]["items"]
    issues = [worker_report.field_issues(item, report["journal"]) for item in items]
    try:
        questions = checked_questions(answer, issues)
    except Invalid:
        raise ValueError("catalog_review_mismatch") from None
    if review["state"] != decision_state(questions) or digest(review["questions"]) != digest(questions):
        raise ValueError("catalog_review_mismatch")
    # checked_questions validated every row, all nine fields and the exact empty string
    # for each positive verdict. A sibling's unresolved goal stays unresolved.
    return [i for i, row in enumerate(answer["items"]) if all(row[k]["reason"] == "ok" for k in FIELDS)]
