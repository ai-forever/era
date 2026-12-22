"""Minimal observations for review. Only signed owner events can populate a durable task."""

from __future__ import annotations

import hashlib
import re
from collections import Counter

EVENT = "host_steps_v1"
CATALOG_GROUPS = True
_BINDING = ("task_id", "agent_id", "borrow_id")
_COLUMNS = ("step", "operation", "status", "shape", "nonempty")
# Adapters supply *templates*, never concrete URLs, query strings, values or response fields.
_ROUTE = re.compile(r"(?:GET|POST|PUT|PATCH|DELETE) /[a-z][a-z_]{0,39}(?:/(?:[a-z][a-z_]{0,39}|\{n\})){1,7}")
_PRIVATE = re.compile(r"auth|token|password|credential|secret|api_key|supervisor|answer|grade|score|ground_truth|payment_card|receipt_code")


_API = re.compile(r"[a-z][a-z_]{0,39}\.(?:show|list|get|search|find|read)_[a-z][a-z_]{0,47}")
_RESTRICTED = re.compile(r"account|login|session|profile|identity|private|passcode|cookie|email|address|phone|otp|identifier|(?:^|_)id(?:s|_|$)")


def valid_catalog(text: object) -> bool:
    """Optional typed metadata from a trusted public reference reader, never raw output."""
    if not isinstance(text, str) or not text or len(text) > 2048:
        return False
    names = text.split(",")
    return (
        names == sorted(set(names))
        and len({name.partition(".")[0] for name in names}) == 1
        and all(_API.fullmatch(name) and not _PRIVATE.search(name) and not any(_RESTRICTED.search(part) for part in name.split(".")) for name in names)
    )


def valid_read_method(name: object) -> bool:
    """Only one allowed public read method. Its signed catalogue and step are checked separately."""
    return isinstance(name, str) and "," not in name and valid_catalog(name)


def public_route(name: object) -> bool:
    """Check the wire grammar. A trusted adapter must additionally use its route catalogue."""
    return isinstance(name, str) and _ROUTE.fullmatch(name) is not None and _PRIVATE.search(name) is None


def _binding(task: dict) -> dict:
    if any(not isinstance(task.get(k), str) or not task[k] for k in _BINDING):
        raise ValueError("host_steps_require_active_borrow")
    return {k: task[k] for k in _BINDING}


def _key(row: dict, *, packed: bool = False) -> tuple:
    if not isinstance(row, dict) or set(row) - {"catalog", "read_method", "catalog_group"} != set(_COLUMNS).union({"count"} if packed else set()):
        raise ValueError("host_steps_invalid_fields")
    if (
        type(row["step"]) is not int
        or not 1 <= row["step"] <= 2147483647
        or not public_route(row["operation"])
        or type(row["status"]) is not int
        or not 100 <= row["status"] <= 599
        or row["shape"] not in ("dict", "list", "none", "scalar", "other")
        or type(row["nonempty"]) is not bool
        or (packed and (type(row["count"]) is not int or not 1 <= row["count"] <= 2147483647))
    ):
        raise ValueError("host_steps_invalid_value")
    if "catalog_group" in row and (
        "catalog" not in row or not isinstance(row["catalog_group"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["catalog_group"])
    ):
        raise ValueError("host_steps_ambiguous_catalog")
    if "read_method" in row:
        method = row["read_method"]
        if (
            "catalog" in row
            or not valid_read_method(method)
            or not row["operation"].startswith("GET /" + method.partition(".")[0] + "/")
            or row["status"] != 200
            or row["shape"] not in ("list", "dict")
            or not row["nonempty"]
            or row.get("count", 1) != 1
        ):
            raise ValueError("host_steps_invalid_read_method")
        return tuple(row[k] for k in _COLUMNS) + ("read_method", method)
    if "catalog" in row:
        if (
            row["operation"] != "GET /api_docs/api_descriptions"
            or row["status"] != 200
            or row["shape"] != "list"
            or row["nonempty"] is not True
            or row.get("count", 1) != 1
            or not valid_catalog(row["catalog"])
        ):
            raise ValueError("host_steps_invalid_catalog")
        key = tuple(row[k] for k in _COLUMNS) + ("catalog", row["catalog"])
        return key + (("catalog_group", row["catalog_group"]) if "catalog_group" in row else ())
    return tuple(row[k] for k in _COLUMNS)


def _unique_reference(rows: list[dict]) -> None:
    freq = Counter(r["step"] for r in rows)
    groups: dict[int, list[dict]] = {}
    for row in rows:
        if "catalog" in row:
            groups.setdefault(row["step"], []).append(row)
    for step, group in groups.items():
        if freq[step] == 1 and "catalog_group" not in group[0]:
            continue
        # Every operation on a batched step is a complete, distinct catalogue.
        # Binding the entire set to every row keeps dropped siblings detectable.
        values = [row["catalog"] for row in group]
        bound = hashlib.sha256("|".join(sorted(values)).encode()).hexdigest()
        if (
            len(group) < 2
            or freq[step] != len(group)
            or len({value.partition(".")[0] for value in values}) != len(group)
            or any(row.get("catalog_group") != bound for row in group)
        ):
            raise ValueError("host_steps_ambiguous_catalog")
    catalogs: dict[str, set[str]] = {}
    earlier: set[str] = set()
    for r in rows:
        if "catalog" in r:
            catalogs.setdefault(r["catalog"].partition(".")[0], set()).add(r["catalog"])
    for r in sorted(rows, key=lambda a: a["step"]):
        if "catalog" in r:
            earlier.update(r["catalog"].split(","))
        if "read_method" in r:
            method = r["read_method"]
            if freq[r["step"]] != 1 or method not in earlier or len(catalogs.get(method.partition(".")[0], set())) != 1:
                raise ValueError("host_steps_unbound_read_method")


def summarize(task: dict, rows: list[dict]) -> dict:
    """Build the unsigned body. Calling this helper does not grant host authority."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("host_steps_empty")
    counts = Counter(_key(row) for row in rows)
    _unique_reference(rows)
    return {
        "event": EVENT,
        "binding": _binding(task),
        "rows": [
            dict(
                zip(_COLUMNS, key[: len(_COLUMNS)], strict=True),
                count=counts[key],
                **dict(zip(key[len(_COLUMNS) :: 2], key[len(_COLUMNS) + 1 :: 2], strict=True)),
            )
            for key in sorted(counts, key=lambda x: x[0])
        ],
    }


def checked(task: dict, observation: dict) -> dict:
    """Revalidate the projection at capture and whenever a task context is reconstructed."""
    if (
        not isinstance(observation, dict)
        or set(observation) != {"event", "binding", "rows"}
        or observation["event"] != EVENT
        or observation["binding"] != _binding(task)
    ):
        raise ValueError("host_steps_binding_mismatch")
    rows = observation["rows"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("host_steps_empty")
    keys = [_key(row, packed=True) for row in rows]
    _unique_reference(rows)
    if len(set(keys)) != len(keys) or keys != sorted(keys, key=lambda x: x[0]):
        raise ValueError("host_steps_invalid_order")
    return {"event": EVENT, "binding": _binding(task), "rows": [dict(r) for r in rows]}


def for_review(task: dict) -> dict:
    """Only call with a host-owned task loaded from the owner journal."""
    observation = checked(task, task[EVENT])
    return {"source": "signed_host", "task_id": task["task_id"], "rows": observation["rows"]}
