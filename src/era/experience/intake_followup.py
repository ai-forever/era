"""Consolidate FA follow-ups without discarding any unmet field requirement."""

from __future__ import annotations

from collections.abc import Iterator
from copy import deepcopy
from unicodedata import normalize

from ..foundation.runtime_io import digest


def _text(question: str) -> str:
    return " ".join(normalize("NFC", question).casefold().split()).rstrip(" ?!.…")


def _gaps(review: dict) -> Iterator[dict]:
    for q in review["questions"]:
        yield dict(item=q["item"], field=q["field"], reason=q["reason"], asked_round=review["round"])
        for extra in q.get("also_required", []):
            yield dict(item=q["item"], **extra, asked_round=review["round"])
    yield from review.get("unresolved", [])


def retained(receipt: dict, prior: dict) -> dict:
    """An identical, nonempty reply cannot resample the FA or waive an open issue."""
    unresolved = list(_gaps(prior))
    if not unresolved or prior["state"] not in ("clarification_required", "rejected"):
        raise ValueError("experience_history_mismatch")
    body = dict(receipt, state=prior["state"], questions=[], unresolved=unresolved, retained_from=prior["review_sha256"])
    # The latest signed review owns the queue. An acknowledgement is not a
    # withdrawal and must retain every item's pins and previous objections.
    if "fact_checks" in prior:
        body["fact_checks"] = deepcopy(prior["fact_checks"])
    if prior.get("no_additional_input"):
        body["no_additional_input"] = True
    return {**body, "review_sha256": digest(body)}


def _unchanged(report: dict, prior: dict) -> dict[tuple[int, str], dict]:
    # An edit to a sibling or a reorder cannot clear an unchanged observation.
    # An appended journal may actually resolve the issue, so let FA review it.
    raw = prior.get("previous_experience")
    if not raw or digest(dict(report, positive_experience=raw)) != prior["report_sha256"]:
        return {}
    by_content: dict[str, dict[str, dict]] = {}
    for gap in _gaps(prior):
        if raw["items"]:
            fields = by_content.setdefault(digest(raw["items"][gap["item"]]), {})
            if gap["field"] not in fields or gap["reason"] == "negative":
                fields[gap["field"]] = gap
    return {
        (i, field): dict(gap, item=i)
        for i, item in enumerate(report["positive_experience"]["items"])
        for field, gap in by_content.get(digest(item), {}).items()
    }


def _anchors(items: list[dict]) -> list[set[str]]:
    # Match edited entries by stable observations, never by position alone. An
    # ambiguous anchor shared by siblings cannot suppress either one's question.
    groups: dict[str, list[int]] = {}
    result: list[set[str]] = [set() for _ in items]
    for i, item in enumerate(items):
        result[i].add(digest(["item", item]))
        for keys in (("goal", "action"), ("action", "evidence"), ("goal", "evidence"), ("action", "result")):
            if all(isinstance(item.get(k), str) and item[k].strip() for k in keys):
                groups.setdefault(digest({k: item[k] for k in keys}), []).append(i)
    for value, positions in groups.items():
        if len(positions) == 1:
            result[positions[0]].add(value)
    return result


def focus_fact_gaps(questions: list[dict], checks: list[dict], issues: list[dict[str, str]]) -> list[dict]:
    """Keep dependencies for FA rechecking without asking for edits to otherwise valid fields."""
    by_item = {c["item"]: c for c in checks if c["needs_evidence"]}
    prompts = {q["item"]: _text(q["question"]) for q in questions if q["field"] == "check" and q["reason"] in ("unsupported", "unclear")}
    direct = []
    for q in questions:
        i, field = q["item"], q["field"]
        if (
            i in by_item
            and field != "check"
            and field not in issues[i]
            and q["reason"] in ("unsupported", "unclear")
            and prompts.get(i) == _text(q["question"])
        ):
            by_item[i].setdefault("dependent_fields", []).append(field)
        else:
            direct.append(q)
    return direct


def stop_circular(questions: list[dict], history: list[dict], checks: list[dict]) -> list[dict]:
    """Withhold a repeated assertion without inviting the author to keep rewording it."""
    stalled: dict[int, int] = {}
    for c in checks:
        if c["assessment"] != "restated" or not c["needs_evidence"]:
            continue
        for prior in history:
            for prev in prior.get("fact_checks", []):
                if (
                    prev["assessment"] == "restated"
                    and prev["needs_evidence"]
                    and prev["claim_sha256"] == c["claim_sha256"]
                    and prev["evidence_sha256"] == c["evidence_sha256"]
                    and prev["compared"] == c["compared"]
                    and prev["distinct_passages"] == c["distinct_passages"]
                ):
                    stalled.setdefault(c["item"], prior["round"])
    held: list[dict] = []
    for q in questions:
        if q["item"] in stalled:
            held.extend(_gaps(dict(questions=[q], round=stalled[q["item"]])))
    questions[:] = [q for q in questions if q["item"] not in stalled]
    return held


def consolidate(questions: list[dict], report: dict, history: list[dict], *, refreshed: bool = False) -> tuple[list[dict], list[dict]]:
    """One prompt per shared basis per item. Keep repeated questions as unmet fields."""
    unresolved = _unchanged(report, history[-1]) if history and not refreshed else {}
    asked: dict[tuple[str, str, str], int] = {}
    for prior in history:
        raw = prior.get("previous_experience")
        if not raw or not raw["items"]:
            continue  # optional discovery has no worker-authored item yet
        anchors = _anchors(raw["items"])
        for question in prior["questions"]:
            for key in anchors[question["item"]]:
                for field in [question, *question.get("also_required", [])]:
                    asked[key, field["field"], _text(question["question"])] = prior["round"]

    current = _anchors(report["positive_experience"]["items"]) if asked else []
    groups: dict[tuple[int, str], dict] = {}
    for q in questions:
        i, field, reason = q["item"], q["field"], q["reason"]
        if (i, field) in unresolved:
            if reason == "negative":
                unresolved[i, field]["reason"] = reason
            continue
        text = _text(q["question"])
        last = max((asked.get((k, field, text), 0) for k in current[i]), default=0) if asked else 0
        if last:
            unresolved[i, field] = dict(item=i, field=field, reason=reason, asked_round=last)
        elif (i, text) in groups:
            groups[i, text].setdefault("also_required", []).append(dict(field=field, reason=reason))
        else:
            groups[i, text] = dict(q)
    return list(groups.values()), list(unresolved.values())
