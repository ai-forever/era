"""Ground catalog-independent subquestions and explicit source names before addressing memory."""

from __future__ import annotations

import re
from .situation_fragments import TaskFragments
from .situation_schema import SituationEncodingError


def _rows(value: object, fields: set[str], limit: int) -> list[dict]:
    if not isinstance(value, list) or len(value) > limit or any(not isinstance(row, dict) or set(row) != fields for row in value):
        raise SituationEncodingError("invalid_situation_scope")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise SituationEncodingError("invalid_situation_scope_label")
    return " ".join(value.casefold().split())


def grounded_parts(value: object, fragments: TaskFragments, evidence: list[dict]) -> list[dict]:
    """Keep subquestion obligations inside their own source fragment and the main frozen evidence."""
    allowed = {(r["constraint"], r["fragment_id"]) for r in evidence}
    parts = []
    for row in _rows(value, {"goal", "relation", "constraints", "fragment_id"}, 8):
        span = fragments.resolve(row["fragment_id"])
        claims = row["constraints"]
        if not isinstance(claims, list) or len(claims) > 64:
            raise SituationEncodingError("invalid_subquestion_constraints")
        labels = sorted({_text(c) for c in claims})
        if any((label, span["fragment_id"]) not in allowed for label in labels):
            raise SituationEncodingError("ungrounded_subquestion_constraint")
        part = {**span, "goal": _text(row["goal"]), "relation": _text(row["relation"]), "constraints": labels}
        if part not in parts:
            parts.append(part)
    return parts


def conflicting_source_id(condition: dict, sources: list[tuple[str, str, dict]]) -> dict | None:
    """A source.<kind>.id equality requires that exact input. Membership admits substitutions."""
    role = re.fullmatch(r"source\.([\w-]+)\.id", condition["fact"])
    if not role or condition.get("op") not in {"eq", "in"}:
        return None
    ids = condition["value"] if condition["op"] == "in" else [condition["value"]]
    if not all(isinstance(item, str) for item in ids):
        return None
    matches = {name for kind, name, _ in sources if kind == role[1]}
    if not matches or matches.intersection(ids):
        return None
    return {**next(span for kind, _, span in sources if kind == role[1]), "required_source_quote": condition["fact"]}
