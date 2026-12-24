"""Translate a review into a scoped revision, without giving a model authority over evidence.

The host passes the saved report, the actual review receipt and the operator's
responses. Observations stay on the host. The server still validates the entire
revised report including context, identity, receipt and evidence on resubmission.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from ..core.decision_policy import neutral_answer
from ..core.worker_report import POSITIVE_FIELDS, field_issues
from ..foundation.runtime_io import digest

# These fields cannot be relabelled by a revision. The author can explain them.
_FIXED = {"type", "status", "result"}


def review_fields(review: dict[str, Any], count: int) -> list[tuple[int, str]]:
    """Extract the requested clarification fields and their item indices."""
    if review.get("state") != "clarification_required" or not review.get("clarification_id"):
        raise ValueError("review_not_open")
    requested: dict[tuple[int, str], None] = {}
    for question in review["questions"]:
        index = question["item"]
        if type(index) is not int or not 0 <= index < count:
            raise ValueError("bad_review_reference")
        for entry in [question, *question.get("also_required", [])]:
            field = entry["field"]
            if field not in (*POSITIVE_FIELDS, "type", "status"):
                raise ValueError("bad_review_field")
            requested[index, field] = None
    return list(requested)


def revise_report(
    report: dict[str, Any],
    review: dict[str, Any],
    responses: list[dict[str, Any]],
    *,
    source: str = "",
    locked_actions: dict[int, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a full resubmittable report and a separate audit trail of field dispositions.

    Only the calling host supplies optional additional source material. For
    executable procedures a locked action prevents the substitution of another
    program. Its explanation goes in the same item, outside the locked text.
    """
    prior = report["positive_experience"]
    if review.get("context_id", prior["context_id"]) != prior["context_id"]:
        raise ValueError("review_context_mismatch")
    revised = deepcopy(report)
    for k in ("clarification_id", "clarification_answer"):
        revised.pop(k, None)
    revised["clarification_id"] = review["clarification_id"]
    items = revised["positive_experience"]["items"]
    requested = review_fields(review, len(items))
    answers = {}
    for row in responses:
        if set(row) != {"item", "field", "text"} or type(row["item"]) is not int or not isinstance(row["field"], str):
            raise ValueError("invalid_field_reply")
        key = (row["item"], row["field"])
        if key in answers or key not in requested:
            raise ValueError("unexpected_field_reply")
        text = row["text"]
        if not isinstance(text, str) or len(text) > 1024 or len(text.splitlines()) > 1:
            raise ValueError("invalid_field_text")
        answers[key] = text.strip()
    if source and source not in revised["journal"]:
        revised["journal"] += "\nAdditional original source:\n" + source
    trace: dict[str, Any] = dict(before=digest(report), fields=[], source=digest(report["journal"]))
    explanations: dict[int, list[str]] = {}
    for i, field in requested:
        item = items[i]
        value = answers.get((i, field), "")
        status = "unknown"
        if value and value.casefold() not in ("unknown", "decline") and not neutral_answer(value):
            if field == "evidence":
                if 4 <= len(value) <= 512 and (value in report["journal"] or value in source):
                    item[field] = value
                    status = "source_span"
                else:
                    status = "unsupported_span"
            elif field == "action" and i in (locked_actions or {}):
                # The submitted program stays a verbatim suffix, in its own field.
                if "steps:" in value.casefold() or len(value) + len(item["action"]) + 1 > 4096:
                    status = "locked"
                else:
                    item["action"] = value + " " + item["action"]
                    status = "explained_action"
            elif field in _FIXED:
                explanations.setdefault(i, []).append(f"{field} — {value}")
                status = "explanation"
            else:
                item[field] = value
                status = "revised"
        trace["fields"].append(dict(item=i, field=field, state=status))
    for j, notes in explanations.items():
        name = "limits"
        updated = " ".join([items[j].get(name, ""), *notes]).strip()
        if len(updated) > 4096:
            raise ValueError("explanation_overflow")
        items[j][name] = updated
    for idx, locked in (locked_actions or {}).items():
        if prior["items"][idx]["action"] != locked or not items[idx]["action"].endswith(locked):
            raise ValueError("action_changed")
    for idx, item in enumerate(items):
        previous = field_issues(prior["items"][idx], report["journal"])
        if set(field_issues(item, revised["journal"])) - set(previous):
            raise ValueError("revision_introduces_invalid_fields")
    if prior == revised["positive_experience"] and revised["journal"] == report["journal"]:
        revised["clarification_answer"] = "unknown"
    trace["after"] = digest(revised)
    trace["scope_changed"] = any(old.get(k) != item.get(k) for old, item in zip(prior["items"], items, strict=True) for k in ("goal", "when", "limits"))
    return revised, trace
