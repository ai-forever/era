"""Read-only readiness of admitted Era materials; never opens the memory DB.

Technical schema names remain those of the existing query protocol. A ready
file is not evidence of live client support, model availability or task benefit.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import time
from typing import Never

from ..core.card_contract import validate_query_catalog
from ..foundation.operation_metrics import stage
from ..foundation.runtime_io import io_path as _io_path
from ..foundation.runtime_io import read_bounded

MAX_MEMORY_BYTES = 256 * 1024 * 1024


def strict_json(raw: str | bytes) -> dict | list | str | int | float | bool | None:
    """Decode JSON while rejecting duplicate keys and unsupported non-finite numeric constants."""

    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("duplicate_json_key")
            value[key] = item
        return value

    def constant(_: str) -> Never:
        raise ValueError("nonfinite_json_number")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def inspect_memory(path: str | Path, namespace: str, *, now: float | None = None, allow_empty: bool = False, expected_sha256: str | None = None) -> dict:
    """Return diagnostics only: no writes, model calls, or service construction.

    Empty memory requires an explicit owner setting and zero source records.
    Held-only, future-only and expired materials cannot look intentionally empty.
    Integrity errors fail closed; legitimately expired cards remain diagnostics.
    """
    status, _, _ = _inspect_memory(path, namespace, now=now, allow_empty=allow_empty, expected_sha256=expected_sha256)
    return status


def _inspect_memory(
    path: str | Path | None,
    namespace: str,
    *,
    now: float | None = None,
    allow_empty: bool = False,
    expected_sha256: str | None = None,
) -> tuple[dict, dict | None, dict | None]:
    """Return readiness and, only for ready inputs, the checked catalog and admission."""
    result: dict = {
        "schema": "era-memory-readiness-v1",
        "state": "missing",
        "ready": False,
        "reason": "memory_not_configured",
        "path": None,
        "sha256": None,
        "revision": None,
        "namespace": namespace,
        "counts": {"source": 0, "admitted": 0, "held": 0, "expired": 0, "not_yet_valid": 0},
    }
    if (now is not None and (type(now) not in (int, float) or not math.isfinite(now))) or not isinstance(namespace, str) or not namespace.strip():
        return {**result, "state": "invalid", "reason": "invalid_readiness_arguments"}, None, None
    if not path:
        return result, None, None
    location = Path(path).expanduser().resolve()
    result["path"] = str(location)
    io_location = _io_path(location)
    if not io_location.exists():
        return {**result, "reason": "memory_file_missing"}, None, None
    try:
        if not io_location.is_file():
            raise ValueError("memory_not_regular_file")
        with stage("catalog_read", count=1), io_location.open("rb") as stream:
            raw = read_bounded(stream, MAX_MEMORY_BYTES, "memory_file_too_large")
        result["sha256"] = hashlib.sha256(raw).hexdigest()
        if expected_sha256 is not None and result["sha256"] != expected_sha256:
            raise ValueError("memory_hash_mismatch")
        with stage("catalog_parse", bytes=len(raw), count=1):
            value = strict_json(raw.decode("utf-8-sig"))
        # The product requires explicit namespace binding. Legacy library
        # compatibility with a namespace-free file is not an installation policy.
        if not isinstance(value, dict) or value.get("namespace") != namespace:
            raise ValueError("memory_namespace_mismatch")
        with stage("catalog_validate", count=1):
            valid = validate_query_catalog(value, now=time.time() if now is None else now, namespace=namespace)
        result["revision"] = value["revision"]
        rejected = list(valid["rejections"].values())
        result["counts"] = {
            "source": valid["source_count"],
            "admitted": valid["admitted_count"],
            "held": len(value["held_for_review"]),
            "expired": sum("source_expired" in reasons for reasons in rejected),
            "not_yet_valid": sum("source_not_yet_valid" in reasons for reasons in rejected),
        }
        if valid["admitted_count"]:
            return {**result, "state": "ready", "ready": True, "reason": None}, value, valid
        if valid["source_count"] == 0:
            if allow_empty:
                return {**result, "state": "intentionally_empty", "ready": True, "reason": None}, value, valid
            return {**result, "state": "empty", "reason": "empty_memory_not_enabled"}, None, None
        if result["counts"]["expired"] and not result["counts"]["not_yet_valid"]:
            return {**result, "state": "expired", "reason": "no_current_admitted_materials"}, None, None
        return {**result, "state": "unavailable", "reason": "no_current_admitted_materials"}, None, None
    except (OSError, UnicodeError):
        return {**result, "state": "invalid", "reason": "memory_unreadable"}, None, None
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        # Only fixed validation reason codes cross the boundary; never echo raw
        # JSON, file bodies or JSONDecodeError snippets into diagnostics.
        reason = str(exc) if isinstance(exc, ValueError) else "memory_invalid_structure"
        safe = reason if reason.replace(":", "").replace("_", "").isalnum() else "memory_invalid_json"
        return {**result, "state": "invalid", "reason": safe}, None, None


def require_memory(path: str | Path, namespace: str, *, now: float | None = None, allow_empty: bool = False, expected_sha256: str | None = None) -> dict:
    """Revalidate immediately before admission/dispatch; doctor is not a permit."""
    status, _, _ = load_admitted_memory(path, namespace, now=now, allow_empty=allow_empty, expected_sha256=expected_sha256)
    return status


def load_admitted_memory(
    path: str | Path, namespace: str, *, now: float | None = None, allow_empty: bool = False, expected_sha256: str | None = None
) -> tuple[dict, dict, dict]:
    """Read the pinned bytes once and return the status, catalog and admission for this call."""
    status, catalog, admission = _inspect_memory(path, namespace, now=now, allow_empty=allow_empty, expected_sha256=expected_sha256)
    if not status["ready"] or catalog is None or admission is None:
        raise ValueError("memory_not_ready:" + status["state"] + ":" + status["reason"])
    return status, catalog, admission
