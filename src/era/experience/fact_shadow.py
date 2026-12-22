"""Offline owner comparison of individually approved bindings on legacy fact records.

This module has no storage adapter, active index pointer, or worker-facing
route. The caller supplies an authorized reader over its own snapshot. Index
entries retain version references and digests only. Queries compare exact
addresses; their hits are candidates for review, never factual answers.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import astuple, dataclass, replace

from ..core import fact_binding
from ..core.fact_vocabulary import POLICY, canonical_pair, directed_fact
from ..foundation import config
from ..foundation.runtime_io import digest
from . import beacon, provenance

SCHEMA = "era-fact-shadow-v1"
Reader = Callable[[str, float], tuple[dict, str] | None]


@dataclass(frozen=True)
class Proposal:
    """An owner annotation of one legacy version. Empty period means explicitly unqualified."""

    artifact_id: str
    version: int
    goal: str
    relation: str
    subject: str
    value: str
    period: str
    polarity: str


@dataclass(frozen=True)
class _Entry:
    aid: str
    version: int
    source: str
    original_key: str
    projected_key: str
    claim: str


@dataclass(frozen=True)
class Snapshot:
    """An immutable offline view and a reproducible reference to its original versions."""

    original: str
    revision: str
    _entries: tuple[_Entry, ...]


def _snapshot(entries: tuple[_Entry, ...]) -> Snapshot:
    original = digest([SCHEMA, [(e.aid, e.version, e.source, e.original_key) for e in entries]])
    revision = digest([SCHEMA, fact_binding.SCHEMA, POLICY, [astuple(e) for e in entries]]) if any(e.projected_key for e in entries) else original
    return Snapshot(original, revision, entries)


def _source(aid: str, version: int, read: Reader, now: float) -> tuple[dict, dict, str] | None:
    if isinstance(now, bool) or not math.isfinite(now) or now <= 0:
        raise ValueError("invalid_shadow_time")
    # The reader checks visibility, scope, lineage, prerequisites and source
    # access on every invocation, including rollback. Absence grants nothing.
    record = read(aid, now)
    if record is None:
        return None
    row, journal = record
    if (
        row.get("id") != aid
        or type(row.get("version")) is not int
        or row["version"] != version
        or row.get("kind") != "знание"
        or row.get("status") not in config.READABLE_ARTIFACT_STATUSES
        or row.get("retired", True)
        or not row.get("source_task_id")
        or not provenance.within_window(row, now)
        or not fact_binding.binds_journal(row["body"], journal)
    ):
        return None
    statement, _, span = fact_binding.parts(row["body"])
    if not span or fact_binding.citation_quality(journal, span, statement) != "literal":
        return None
    meta = beacon.validate_metadata(json.loads(row["beacon_json"]))
    if "claim" in meta:
        return None
    keys = (
        "id",
        "version",
        "kind",
        "status",
        "author_id",
        "source_task_id",
        "class_key",
        "env",
        "subnet_id",
        "pre_json",
        "preconditions",
        "created_at",
        "valid_from",
        "valid_until",
        "supersedes",
        "origin",
        "title",
        "body",
        "beacon_json",
    )
    return row, meta, digest({key: row.get(key) for key in keys})


def _key(address: dict, subject: str, period: str) -> str:
    pair = canonical_pair(address["goal"], address["relation"])
    return digest([pair, address["constraints"], fact_binding.norm(subject), fact_binding.norm(period)])


def _project(request: Proposal, read: Reader, now: float) -> _Entry | None:
    aid, version = request.artifact_id, request.version
    if not isinstance(aid, str) or not aid or type(version) is not int or version < 1:
        raise ValueError("invalid_shadow_reference")
    found = _source(aid, version, read, now)
    if not found:
        return None
    row, meta, source = found
    original = digest(meta["address"])
    # Preserve the old constraints, dependencies and preconditions exactly.
    meta["address"].update(goal=request.goal, relation=request.relation)
    meta = beacon.validate_metadata(meta)
    draft = {key: getattr(request, key) for key in ("subject", "value", "period", "polarity")}
    claim = fact_binding.issue(row["body"], draft, meta)
    if not directed_fact(request.goal, request.relation):
        raise ValueError("unknown_shadow_relation")
    projected = _key(meta["address"], request.subject, request.period)
    return _Entry(aid, version, source, original, projected, digest(claim))


def _plan(proposals: Sequence[Proposal], read: Reader, now: float) -> tuple[_Entry, ...]:
    seen = set()
    entries = []
    for item in proposals:
        if item.artifact_id in seen:
            raise ValueError("duplicate_shadow_request")
        seen.add(item.artifact_id)
        entry = _project(item, read, now)
        if entry:
            entries.append(entry)
    return tuple(sorted(entries, key=lambda e: e.aid))


def _approval(entry: _Entry) -> str:
    return digest([SCHEMA, fact_binding.SCHEMA, POLICY, astuple(entry)])


def preview(proposals: Sequence[Proposal], read: Reader, *, now: float) -> list[dict]:
    """Return one review fingerprint per authorized, supported annotation. No implicit approval."""
    return [{"id": e.aid, "version": e.version, "source_sha256": e.source, "approval_sha256": _approval(e)} for e in _plan(proposals, read, now)]


def build(proposals: Sequence[Proposal], approvals: Mapping[str, str], read: Reader, *, now: float) -> Snapshot:
    """Revalidate all records and require the exact reviewed digest of every included change."""
    entries = _plan(proposals, read, now)
    if len(entries) != len(proposals) or dict(approvals) != {e.aid: _approval(e) for e in entries}:
        raise ValueError("shadow_approval_missing_or_stale")
    return _snapshot(entries)


def rollback(snapshot: Snapshot) -> Snapshot:
    """Drop projected keys in a separate view. Original readers and records are untouched."""
    if snapshot != _snapshot(snapshot._entries):
        raise ValueError("shadow_revision_mismatch")
    return _snapshot(tuple(replace(e, projected_key="", claim="") for e in snapshot._entries))


def compare(snapshot: Snapshot, query: dict, read: Reader, *, now: float) -> dict:
    """Return only exact address hits among still-visible, unchanged, approved versions."""
    if snapshot != _snapshot(snapshot._entries):
        raise ValueError("shadow_revision_mismatch")
    if set(query) != {"goal", "relation", "constraints", "subject", "period"} or not isinstance(query["constraints"], list):
        raise ValueError("invalid_shadow_query")
    if any(not isinstance(query[key], str) or not query[key].strip() for key in ("goal", "relation", "subject")) or not isinstance(query["period"], str):
        raise ValueError("invalid_shadow_query")
    if any(not isinstance(term, str) or not term.strip() for term in query["constraints"]):
        raise ValueError("invalid_shadow_constraints")
    address = {key: fact_binding.norm(query[key]) for key in ("goal", "relation")}
    literal = dict(address, constraints=sorted({fact_binding.norm(c) for c in query["constraints"]}))
    original = digest(literal)
    projected = _key(literal, query["subject"], query["period"])
    before, after = [], []
    for entry in snapshot._entries:
        found = _source(entry.aid, entry.version, read, now)
        if not found or found[2] != entry.source:
            continue
        if entry.original_key == original:
            before.append(entry.aid)
        if entry.projected_key == projected:
            after.append(entry.aid)
    return {"before": before, "after": after if snapshot.revision != snapshot.original else list(before)}
