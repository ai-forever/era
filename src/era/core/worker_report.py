"""Era's bounded worker-to-platform lesson report contract.

The worker authors raw conclusions. Transport code only parses this envelope;
Era's encoder and judges subsequently decide typing and admission. Parsing does
not infer a lesson from prose, rewrite its content, or establish its truth.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

MAX_LESSONS = 5
_EXTENDED = ContextVar("era_extended_lessons", default=False)


@contextmanager
def unbounded() -> Iterator[None]:
    """Omit the item-count quota only while the owner explicitly requests this."""
    token = _EXTENDED.set(True)
    try:
        yield
    finally:
        _EXTENDED.reset(token)


def lesson_limit() -> int | None:
    """Return the active intake quota, or None when this owner requests all items."""
    return None if _EXTENDED.get() else MAX_LESSONS


def too_many(items: list) -> bool:
    """Check the proposal count under the current owner scope."""
    bound = lesson_limit()
    return bound is not None and len(items) > bound


MAX_TOTAL_CHARS = 2_000_000
MAX_DOCUMENT_CHARS = 1_000_000


def normalize_lessons(raw: object) -> list[str]:
    """Validate a raw list before deduplication; preserve each author's body."""
    if not isinstance(raw, list):
        raise ValueError("lessons_must_be_array")
    if too_many(raw):
        raise ValueError("too_many_lessons")
    if any(not isinstance(item, str) or not item.strip() for item in raw):
        raise ValueError("lessons_must_be_nonempty_strings")
    if sum(len(item) for item in raw) > MAX_TOTAL_CHARS:
        raise ValueError("lesson_character_budget_exceeded")
    if any(len(item) > MAX_DOCUMENT_CHARS for item in raw):
        raise ValueError("lesson_document_character_budget_exceeded")
    lessons, seen = [], set()
    for item in raw:
        normalized = item.replace("\r\n", "\n").strip("\n")
        if normalized not in seen:
            seen.add(normalized)
            lessons.append(item)
    return lessons


POSITIVE_TYPES = ("procedure", "fact", "decision", "tool", "check", "pattern", "example", "optimization")
POSITIVE_FIELDS = ("goal", "when", "action", "result", "check", "limits", "evidence")


def _wire_field(item: dict, key: str) -> str:
    """Keep legacy single-line bodies byte-identical. Never insert another field via a newline."""
    value = item[key].strip()
    if item["type"] == "fact" and len(value.splitlines()) > 1:
        if key == "result":
            raise ValueError("fact_requires_single_statement")
        # ASCII escaping includes NEL and Unicode line/paragraph separators.
        return f"{key}[json]: " + json.dumps(value, ensure_ascii=True)
    return f"{key}: {value}"


def fact_field(line: str, key: str) -> str:
    """Parse only the canonical encoding emitted by the worker contract."""
    if line.startswith(key + ": "):
        value = line[len(key) + 2 :]
    elif key != "result" and line.startswith(key + "[json]: "):
        try:
            value = json.loads(line[len(key) + 8 :])
        except (ValueError, RecursionError) as exc:
            raise ValueError("invalid_fact_fields") from exc
        if not isinstance(value, str) or _wire_field({"type": "fact", key: value}, key) != line:
            raise ValueError("invalid_fact_fields")
    else:
        raise ValueError("invalid_fact_fields")
    if not value.strip() or len(value) > 4096:
        raise ValueError("invalid_fact_fields")
    return value


def field_issues(item: dict, journal: str) -> dict[str, str]:
    """Collect every structural defect before asking the FA to assess meaning."""
    keys = ("type", "status", *POSITIVE_FIELDS)
    if not isinstance(item, dict) or set(item).difference(keys):
        raise ValueError("experience_item_fields")
    issues = {}
    for field in keys:
        value = item.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            issues[field] = "missing"
        elif not isinstance(value, str) or len(value) > 4096:
            issues[field] = "unclear"
        elif field == "type" and value not in POSITIVE_TYPES:
            issues[field] = "inconsistent"
        elif field == "status" and value != "observed_success":
            issues[field] = "negative"
        elif field == "result" and item.get("type") == "fact" and len(value.strip().splitlines()) != 1:
            issues[field] = "unclear"
        elif field == "evidence" and (not 4 <= len(value.strip()) <= 512 or value.strip() not in journal):
            issues[field] = "unsupported"
    return issues


def context_id(project: str, session: str, task_id: str, worker_id: str) -> str:
    """Correlation only. Authorization remains in task ownership and the borrow."""
    keys = ["era-worker-v1", project, session, task_id, worker_id]
    return hashlib.sha256(json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def request(binding: str) -> dict:
    """Era authors the request before work. An empty set is always legitimate."""
    return {
        "schema": "era-positive-v1",
        "context_id": binding,
        "max_items": lesson_limit(),
        "types": list(POSITIVE_TYPES),
        "required_per_item": ["type", "status", *POSITIVE_FIELDS],
        "status": "observed_success",
        "instructions": (
            "Return positive_experience={context_id,items:[...]} instead of legacy candidates. "
            "One independently reusable successful step or verified finding per item. Use status=observed_success even if the whole task ended in failure. Admission is decided separately. Include prerequisites in when, "
            "what worked in action, observed effect in result, how to verify in check, applicability limits in limits. "
            "For a fact, give one self-contained statement on one line in result. "
            "Use a short exact, non-sensitive quote from the journal as evidence. "
            "Preserve the smallest supported observation even if an adjacent claim is unverified. "
            "For a numbered tool observation put the exact Step N and actual public app.method in both action and the quoted journal sentence. "
            "Include what the response showed and how you checked it in that sentence. For a read, separate the returned shape from any inference about its contents. Use only visible steps and method names. "
            "Never infer unseen paths, arguments, values or success. For a read, describe what you inspected in its actual response. "
            "Only positive results. Omit failed, uncertain and unsupported attempts. Use items=[] when none. "
            "Evidence is a claim for independent review, never automatic approval."
        ),
    }


def proposals(raw: object, binding: str, journal: str, *, observations: list[str] | None = None) -> list[str]:
    """Parse the typed alternative. A quotation anchors a claim, it never signs a check.

    Native executors restrict quotes further to completed, non-error environment tool
    observations. External worker journals are untrusted and still go through admission.
    No raw journal quotes, session identifiers or worker identifiers are exported.
    """
    if not isinstance(raw, dict) or set(raw) != {"context_id", "items"} or raw["context_id"] != binding or not binding:
        raise ValueError("experience_context_mismatch")
    items = raw["items"]
    if not isinstance(items, list) or too_many(items):
        raise ValueError("experience_items_limit")
    bodies, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"type", "status", *POSITIVE_FIELDS} or item["type"] not in POSITIVE_TYPES:
            raise ValueError("experience_item_fields")
        if item["status"] != "observed_success":
            raise ValueError("experience_requires_positive_result")
        if any(not isinstance(item[f], str) or not item[f].strip() or len(item[f]) > 4096 for f in POSITIVE_FIELDS):
            raise ValueError("experience_item_text")
        quote = item["evidence"].strip()
        if not 4 <= len(quote) <= 512 or not (any(quote in obs for obs in observations) if observations is not None else quote in journal):
            raise ValueError("experience_evidence_not_found")
        body = "\n".join([f"Type: {item['type']}"] + [_wire_field(item, k) for k in POSITIVE_FIELDS if k != "evidence"])
        if body not in seen:
            seen.add(body)
            start = journal.find(quote)
            source = f"journal[{start}:{start + len(quote)}]" if start >= 0 else "tool"
            bodies.append(body + "\nEvidence " + source + " SHA256: " + hashlib.sha256(quote.encode()).hexdigest())
    return normalize_lessons(bodies)
