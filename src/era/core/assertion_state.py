"""Resolve the current values of already grounded claims in one task revision."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

_FIELDS = frozenset({"batch.serial", "batch.status", "invoice.number", "invoice.serial", "invoice.status", "machine.serial"})
_NEGATIVE = frozenset({"revoked", "negated"})
_MODES = _NEGATIVE | {"asserted", "hypothetical"}
_TIMES = frozenset({"past", "current", "future"})
_Key = tuple[str, str]


def _token(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _index(claims: list[dict]) -> dict[str, dict]:
    if not isinstance(claims, list):
        raise ValueError("invalid_claims")
    by_id: dict[str, dict] = {}
    types: dict[str, str] = {}
    for row in claims:
        if not isinstance(row, dict) or not all(_token(row.get(k)) for k in ("id", "entity", "field", "mode", "time", "value")):
            raise ValueError("invalid_claim")
        if row["field"] not in _FIELDS or row["mode"] not in _MODES or row["time"] not in _TIMES:
            raise ValueError("invalid_claim")
        kind = row["field"].split(".", 1)[0]
        if types.setdefault(row["entity"], kind) != kind:
            raise ValueError("entity_type_mismatch")
        if row["id"] in by_id:
            raise ValueError("duplicate_claim_id")
        refs = row.get("replaces")
        if not isinstance(refs, list) or not all(_token(ref) for ref in refs) or len(set(refs)) != len(refs):
            raise ValueError("invalid_replacements")
        by_id[row["id"]] = row
    return by_id


def _closed(by_id: dict[str, dict]) -> set[str]:
    # Validate *all* links, including those outside the current time window.
    closed: set[str] = set()
    for row in by_id.values():
        for ref in row["replaces"]:
            previous = by_id.get(ref)
            if not previous or previous["entity"] != row["entity"] or previous["field"] != row["field"]:
                raise ValueError("invalid_claim_reference")
            if row["mode"] in _NEGATIVE and previous["value"] != row["value"]:
                raise ValueError("revocation_value_mismatch")
        # An expired replacement still retired its predecessors. A plan or
        # hypothesis has not changed the current assignment.
        if row["time"] != "future" and row["mode"] != "hypothetical":
            closed.update(row["replaces"])
    try:
        TopologicalSorter({uid: row["replaces"] for uid, row in by_id.items()}).prepare()
    except CycleError as exc:
        raise ValueError("claim_cycle") from exc
    return closed


def _resolve(rows: list[dict]) -> dict:
    active = [r for r in rows if r["time"] == "current" and r["mode"] != "hypothetical"]
    positive = [r for r in active if r["mode"] == "asserted"]
    values = {r["value"] for r in positive}
    opposing = [r for r in active if r["mode"] in _NEGATIVE and r["value"] in values]
    if len(values) == 1 and not opposing:
        return {"state": "known", "value": positive[0]["value"], "reason": "confirmed", "claims": sorted(r["id"] for r in positive)}
    if positive:
        reason, evidence = "conflict", positive + opposing
    elif active and rows[0]["field"] == "batch.status" and all(r["mode"] == "negated" for r in active):
        # Excluding a status is strictly weaker than establishing its opposite.
        return {
            "state": "unknown",
            "value": None,
            "reason": "negated",
            "excluded": sorted({r["value"] for r in active}),
            "claims": sorted(r["id"] for r in active),
        }
    elif active:
        reason, evidence = ("revoked" if any(r["mode"] == "revoked" for r in active) else "negated"), active
    else:
        reason, evidence = ("hypothetical" if all(r["mode"] == "hypothetical" for r in rows) else "not_current"), rows
    return {"state": "unknown", "value": None, "reason": reason, "claims": sorted(r["id"] for r in evidence)}


def resolve_claims(claims: list[dict]) -> dict[tuple[str, str], dict]:
    """Project one revision by entity and field. Reject malformed graphs atomically.

    The caller authenticates the task, evidence and source before projection.
    Replacements explicitly retire named predecessors, never an entire field.
    A cancelled status is an asserted value. Revoking a value leaves it unknown.
    """
    by_id = _index(claims)
    closed = _closed(by_id)
    groups: dict[_Key, list[dict]] = {}
    for uid, row in by_id.items():
        if uid not in closed:
            groups.setdefault((row["entity"], row["field"]), []).append(row)
    return {key: _resolve(groups[key]) for key in sorted(groups)}
