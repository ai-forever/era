"""Pure replay of immutable, owner-verified observations. No text or signature inference."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Literal

HOST_OBSERVATION_POLICY = "era-autonomy-v1"


def resolves_hold(*, policy: object, observed: float, after: float) -> bool:
    """Only a later verified host state observation supersedes a hold."""
    return policy == HOST_OBSERVATION_POLICY and math.isfinite(observed) and observed > after


@dataclass(frozen=True)
class Subject:
    """Address of one property in one task scope."""

    scope: str
    kind: str
    identity: str
    field: str


@dataclass(frozen=True)
class Observation:
    """Projection of an event already authenticated by the owner, never a worker assertion."""

    key: Subject
    event_id: str
    source: Literal["host", "reading"]
    observed: float
    expires: float
    operation: Literal["confirm", "correct", "revoke", "conflict", "restore", "approve"]
    value: str = ""
    replaces: str = ""
    status_ref: str = ""
    action: str = ""


@dataclass(frozen=True)
class Resolution:
    """Current state with its witness and separate action authorization."""

    reason: str
    witness: str = ""
    value: str | None = None
    authorized: bool = False


def replay(history: list[Observation], key: Subject, at: float, *, action: str = "") -> Resolution:
    """Rebuild a property and its dependent approval at an explicit time. Never fall back after expiry."""
    if not math.isfinite(at) or not all((key.scope, key.kind, key.identity, key.field)):
        raise ValueError("invalid_fact_scope")
    entries: dict[str, Observation] = {}
    for item in history:
        if item.key != key:
            continue
        if not item.event_id or not math.isfinite(item.observed) or not math.isfinite(item.expires) or item.expires <= item.observed:
            raise ValueError("invalid_fact_window")
        if item.source not in ("reading", "host") or item.operation not in ("confirm", "correct", "revoke", "conflict", "restore", "approve"):
            raise ValueError("invalid_fact_event")
        if entries.setdefault(item.event_id, item) != item:
            raise ValueError("fact_event_id_conflict")
    current: Observation | None = None
    approval: Observation | None = None
    hold = ""
    for item in sorted(entries.values(), key=lambda e: (e.observed, e.event_id)):
        if item.observed > at:
            break
        if item.operation == "approve":
            if action and item.action == action and item.source == "host" and current and item.status_ref == current.event_id:
                if not hold and current.observed < item.observed < current.expires:
                    approval = item
            continue
        if item.replaces and (not current or current.event_id != item.replaces):
            return Resolution("unresolved_predecessor", item.event_id)
        if current and item.observed == current.observed:
            hold = "conflict"
        elif item.operation in ("revoke", "conflict"):
            hold = item.operation
        elif not item.value or (item.operation == "correct" and not item.replaces):
            return Resolution("missing_evidence", item.event_id)
        elif current and (hold or item.observed >= current.expires or current.value != item.value):
            if item.operation not in ("correct", "restore") or not resolves_hold(
                policy=HOST_OBSERVATION_POLICY if item.source == "host" else None, observed=item.observed, after=current.observed
            ):
                hold = hold or "conflict"
            else:
                hold = ""
        current, approval = item, None
    if not current:
        return Resolution("not_established")
    if hold or at >= current.expires:
        return Resolution(hold or "expired", current.event_id)
    authorized = bool(approval and at < approval.expires)
    return Resolution("approval_required" if action and not authorized else "confirmed", current.event_id, current.value, authorized)
