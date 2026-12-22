"""A common required channel can authorize a narrower reference, never an action."""

from __future__ import annotations

from collections import Counter
import re

from .situation_fragments import TaskFragments, literal_positions

Anchor = tuple[str, int, int]
Row = tuple[str, int, int, str]


def _index(f: TaskFragments, reading: dict) -> dict[Row, dict]:
    result = {}
    for item in reading["constraint_evidence"]:
        label = " ".join(item["constraint"].casefold().split())
        span = f.constraint_span(label, item["fragment_id"])
        key = (span["fragment_id"], span["match_start"], span["match_end"], label)
        if key in result:
            raise ValueError("ambiguous_catalog_span")
        result[key] = item
    if Counter(k[3] for k in result) != Counter(" ".join(c.casefold().split()) for c in reading["constraints"]):
        raise ValueError("missing_catalog_span")
    return result


def shared_channel(f: TaskFragments, first: dict, second: dict) -> tuple[list[Anchor], dict] | None:
    """Compare already validated readings. At most one service quote may include a trailing word."""
    left, right = _index(f, first), _index(f, second)
    if len(left.keys() - right.keys()) != 1 or len(right.keys() - left.keys()) != 1:
        return None
    a, b = next(iter(left.keys() - right.keys())), next(iter(right.keys() - left.keys()))
    if a[:2] != b[:2] or a[2] == b[2]:
        return None
    x, y = left[a], right[b]
    if a[2] > b[2]:
        a, b, x, y = b, a, y, x
    fid, start, end, _ = a
    name = f.task_text[start:end]
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z_]{0,39}", name) or not re.fullmatch(r" [A-Za-z]{1,40}", f.task_text[end : b[2]]):
        return None
    if literal_positions(name, f.task_text) != [(start, end)]:
        return None
    for row, reading, limit in ((x, first, end), (y, second, b[2])):
        if (
            row.get("channel") != name
            or row.get("mode") != "required"
            or row.get("action_fragment_id") != fid
            or reading["action_fragment_id"] != fid
            or row["fragment_id"] != fid
            or row["constraint"] != f.task_text[start:limit]
        ):
            return None
    f.resolve(fid)
    return sorted([key[:3] for key in left.keys() & right.keys()] + [(fid, start, end)]), {"name": name, "fragment_id": fid}


def shared_references(f: TaskFragments, first: dict, second: dict) -> list[Anchor] | None:
    """Keep only identical citations when one reader included one additional plain phrase.

    Both attempts have already failed to bind their subquestions. Neither reading
    can become an actionable task. The spare phrase cannot support a catalogue.
    """
    a, b = sorted((_index(f, reading) for reading in (first, second)), key=len)
    if len(a) < 2 or len(b) != len(a) + 1 or not a.keys() < b.keys() or any(a[k] != b[k] for k in a):
        return None
    if any("channel" in row and row.get("mode") != "required" for row in a.values()):
        return None
    (extra,) = b.keys() - a.keys()
    fid, lo, hi, _ = extra
    row = b[extra]
    if (
        set(row) != {"constraint", "fragment_id"}
        or fid != row["fragment_id"]
        or fid != first["action_fragment_id"]
        or fid != second["action_fragment_id"]
        or row["constraint"] != f.task_text[lo:hi]
        or not re.fullmatch(r"[a-z]+(?: [a-z]+){1,7}", row["constraint"])
        or any(start < hi and lo < end for _, start, end, _ in a)
    ):
        return None
    return sorted(k[:3] for k in a)
