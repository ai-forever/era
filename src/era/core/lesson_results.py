"""Owner-pinned checks on a specific exported lesson. No runtime or worker inputs.

An external evaluator is responsible for observing execution, attributing each
local postcondition to the lesson, and reporting every required verdict. The
owner authenticates that source before pinning the canonical results digest.
Hashes bind those decisions to content; they do not establish trust by themselves.
"""

from __future__ import annotations

from ..foundation.runtime_io import digest, is_sha256

RESULTS_SCHEMA = "era-lesson-results-v1"
VERIFIED_ADMISSION = "era-query-verified-lesson-admission-v1"


def _label(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 500 and value.strip() == value and bool(value)


def _identity(name: str) -> str:
    return " ".join(name.casefold().split())


def index_results(results: object, expected: object, source_hash: str, reviewer: str) -> dict[str, dict] | None:
    """Validate one separately provided batch and index unique results once."""
    if (
        not isinstance(results, dict)
        or set(results) != {"schema", "verifier", "source_sha256", "results"}
        or results["schema"] != RESULTS_SCHEMA
        or results["source_sha256"] != source_hash
        or not _label(results["verifier"])
        or _identity(results["verifier"]) == _identity(reviewer)
        or not isinstance(results["results"], list)
        or len(results["results"]) > 8192
        or not is_sha256(expected)
    ):
        return None
    try:
        if digest(results) != expected:
            return None
    except (TypeError, ValueError, RecursionError):
        return None
    entries: dict[str, dict] = {}
    for row in results["results"]:
        if not isinstance(row, dict) or not _label(row.get("id")) or row["id"] in entries:
            return None
        entries[row["id"]] = row
    return entries


def hold_reason(card: dict, expected: object, row: dict | None, verifier: str) -> str | None:
    """Return a stable owner diagnostic unless every required local check passed."""
    if not isinstance(expected, dict) or set(expected) != {"task_id", "trace_sha256", "check_ids"}:
        return "lesson_check_not_reviewed"
    required = expected["check_ids"]
    if (
        not _label(expected["task_id"])
        or not is_sha256(expected["trace_sha256"])
        or not isinstance(required, list)
        or not 1 <= len(required) <= 256
        or not all(_label(item) for item in required)
        or len(set(required)) != len(required)
    ):
        return "lesson_check_not_reviewed"
    if row is None:
        return "lesson_result_missing"
    author = card.get("author_id")
    if isinstance(author, str) and _identity(author) == _identity(verifier):
        return "lesson_result_not_independent"
    if (
        set(row) != {"id", "source_version", "source_sha256", "task_id", "trace_sha256", "scope", "checks"}
        or row["scope"] != "lesson"
        or row["id"] != card["id"]
        or type(row["source_version"]) is not int
        or row["source_version"] != card["version"]
        or row["source_sha256"] != digest(card)
        or row["task_id"] != expected["task_id"]
        or row["trace_sha256"] != expected["trace_sha256"]
        or ("source_task" in card and card["source_task"] != row["task_id"])
    ):
        return "lesson_result_binding_mismatch"
    checks = row["checks"]
    if not isinstance(checks, list) or len(checks) != len(required):
        return "lesson_check_set_mismatch"
    remaining = set(required)
    for check in checks:
        if not isinstance(check, dict) or set(check) != {"id", "verdict"} or not _label(check["id"]) or check["id"] not in remaining:
            return "lesson_check_set_mismatch"
        if check["verdict"] != "passed":
            return "lesson_check_not_passed"
        remaining.remove(check["id"])
    return None


def receipt(manifest_hash: str, batch_hash: str, source_hash: str, result_hash: str) -> dict[str, str]:
    """Bind the owner decision without copying task identifiers, traces or checks."""
    return {
        "result_sha256": result_hash,
        "binding_sha256": digest([VERIFIED_ADMISSION, manifest_hash, batch_hash, source_hash, result_hash]),
    }
