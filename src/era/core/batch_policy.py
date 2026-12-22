"""Join batch evidence by object before exposing a view to selection or replay."""

from __future__ import annotations

from ..foundation.task_fact_protocol import ACTION_CONFIRMATIONS, BATCH_FIELDS
from . import entity_facts
from .fact_history import HOST_OBSERVATION_POLICY as HOST_OBSERVATION_POLICY, resolves_hold
from .situation_fragments import TaskFragments

STATUS = "batch.status"
SERIALS = BATCH_FIELDS - {STATUS}
BATCH_KEYS = BATCH_FIELDS | ACTION_CONFIRMATIONS
REASONS = frozenset({"cancelled_status_not_resolved", "batch_status_expired", "batch_identity_unresolved", "batch_status_unverified"})


def identifier(value: object) -> str | None:
    """Map historical integer identifiers to their unpadded form; never parse a string."""
    if type(value) is int or (isinstance(value, str) and value.strip()):
        return str(value)
    return None


def current_serial(facts: dict) -> str | None:
    """Return one non-conflicting object ID, without guessing between aliases."""
    ids = {identifier(facts[k]) for k in SERIALS if facts.get(k) is not None}
    return next(iter(ids)) if len(ids) == 1 else None


def applicable_facts(situation: dict) -> dict:
    """Mask a blocked object for every candidate, including conditional dependencies."""
    facts = situation.get("facts", {})
    if not situation.get("batch_restriction"):
        return facts
    return {k: v for k, v in facts.items() if k not in BATCH_KEYS}


def cancellations(f: TaskFragments, record: dict) -> set[str]:
    """Collect live object-specific prohibitions even when the two quoted spans differ."""
    if record.get("scope") != f.scope_sha256 or record.get("text") != f.task_sha256 or record.get("domain") != "batch":
        raise ValueError("invalid_semantic_scope")
    held: set[str] = set()
    for role in ("fa", "verifier"):
        answer = record[role]
        graph = entity_facts.project(f, answer)
        cells = {(c["entity"], c["field"]): c for c in graph["facts"]}
        by_id = {c["id"]: c for c in answer["claims"]}
        for (entity, field), cell in cells.items():
            if field != STATUS:
                continue
            # The assertion projection already removed superseded, historical,
            # hypothetical and negated predicates. Keep conflicts with a live ban.
            if not any(
                by_id[ref]["value"] == "cancelled" and by_id[ref]["mode"] == "asserted" and by_id[ref]["time"] == "current" for ref in cell.get("claims", ())
            ):
                continue
            serial = cells.get((entity, "batch.serial"), {})
            if serial.get("state") == "known":
                held.add(serial["value"])
            elif entity == graph["target"]:
                # Bound ambiguity to the actual live alternatives if present.
                alternatives = {by_id[ref]["value"] for ref in serial.get("claims", ()) if by_id[ref]["mode"] == "asserted" and by_id[ref]["time"] == "current"}
                held.update(alternatives or {"*"})
    return held


def restriction(situation: dict, disputed: set[str], history: list[dict], *, invalid: bool = False, disputed_at: float = 0) -> str | None:
    """Reconstruct restrictions from immutable evidence, never from a previous card choice.

    Only a live, bound status can settle a prior cancellation for that object.
    Re-observing a serial does not reset a restriction. History entries are
    accepted projections in journal order, scoped by the caller to one task.
    """
    facts = situation["facts"]
    proofs = situation.get("fact_evidence", {})
    current = current_serial(facts)
    blocked = set(disputed)
    owner = None
    status_ref = (proofs.get(STATUS) or {}).get("receipt", {}).get("event_id")
    bound = None
    last_cancel: dict[str, float] = {}
    for entry in history:
        name, value = entry["fact"], entry["value"]
        if name in SERIALS:
            owner = identifier(value)
        elif name == STATUS:
            witness = entry.get("source", {}).get("witness", {})
            serial = identifier(entry.get("batch_owner", witness.get("serial", owner)))
            if value == "cancelled" and serial is not None:
                blocked.add(serial)
                last_cancel[serial] = max(last_cancel.get(serial, 0), entry["observed_at"])
            if entry["event_id"] == status_ref:
                bound = serial
    if current is None:
        if any(facts.get(k) is not None for k in SERIALS):
            return "batch_identity_unresolved"
        if invalid or blocked:
            return "batch_status_unverified" if invalid else "cancelled_status_not_resolved"
        return None
    status = facts.get(STATUS)
    if status is not None:
        if status not in ("active", "cancelled") or current != bound:
            return "batch_status_unverified"
        if status == "active":
            if invalid:
                return "batch_status_unverified"
            if current in blocked or "*" in blocked:
                # Reader-local entity IDs cannot override another mention of this serial.
                # Only a verified state observation after the dispute can lift the hold.
                proof = proofs.get(STATUS)
                if not proof or not resolves_hold(
                    policy=proof.get("adapter_policy"), observed=proof["observed_at"], after=max(disputed_at, last_cancel.get(current, 0))
                ):
                    return "cancelled_status_not_resolved"
        return None
    if current in last_cancel:
        return "batch_status_expired"
    if invalid:
        return "batch_status_unverified"
    if current in blocked or "*" in blocked:
        return "cancelled_status_not_resolved"
    return None
