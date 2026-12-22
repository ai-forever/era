"""Version-bound write-time relations admitted by independent panel votes.

No meaning is inferred on reading. Scope is a conjunction of typed facts.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TypedDict
from ..storage.beacon_relations_records import RelationRecords

import hashlib
import json

from . import beacon, version_review
from ..storage import database as db
from ..foundation.runtime_io import canonical

RELATIONS = {"duplicate", "refines", "exception", "supersedes", "alternative", "conflict"}


class _Proposal(TypedDict):
    target_id: str
    target_version: int
    relation: str
    scope: list[dict]


def validate_proposals(value: object, candidate: dict, neighbors: list[dict]) -> list[dict]:
    """Check proposed relation targets and versions against the candidate’s known neighbors."""
    if not isinstance(value, list) or len(value) > 16:
        raise ValueError("invalid_beacon_relation_proposals")
    known = {n["id"]: n for n in neighbors}
    out, seen = [], set()
    for proposed in value:
        if (
            not isinstance(proposed, dict)
            or set(proposed) != {"target_id", "target_version", "relation", "scope", "evidence"}
            or not isinstance(proposed["target_id"], str)
            or not isinstance(proposed["relation"], str)
            or proposed["target_id"] not in known
            or proposed["relation"] not in RELATIONS
            or type(proposed["target_version"]) is not int
            or proposed["target_version"] != known[proposed["target_id"]]["version"]
        ):
            raise ValueError("invalid_beacon_relation_reference")
        scope = proposed["scope"]
        if not isinstance(scope, list) or len(scope) > 64:
            raise ValueError("invalid_beacon_relation_scope")
        scope = [beacon.validate_condition(x) for x in scope]
        if proposed["relation"] == "exception" and not scope:
            raise ValueError("exception_requires_explicit_scope")
        evidence = proposed["evidence"]
        target = known[proposed["target_id"]]
        if (
            not isinstance(evidence, dict)
            or set(evidence) != {"candidate_quote", "target_quote", "reason"}
            or any(not isinstance(x, str) or not x.strip() for x in evidence.values())
            or evidence["candidate_quote"] not in candidate["body"]
            or evidence["target_quote"] not in target["body"]
        ):
            raise ValueError("beacon_relation_evidence_not_grounded")
        if proposed["relation"] in ("refines", "exception", "supersedes"):
            version_review.check_replacement(candidate, proposed["target_id"], scope)
        item = {**proposed, "scope": sorted(scope, key=canonical)}
        key = canonical({k: item[k] for k in ("target_id", "target_version", "relation", "scope")})
        if key in seen:
            raise ValueError("duplicate_beacon_relation_proposal")
        seen.add(key)
        out.append(item)
    return out


def _panel_relations(candidate: dict[str, object], verdicts: list[dict[str, object]]) -> Iterator[tuple[str, _Proposal, dict[str, dict[str, object]]]]:
    groups: dict[str, tuple[_Proposal, dict[str, dict[str, object]]]] = {}
    for verdict in verdicts:
        relations = verdict.get("relations", [])
        if not isinstance(relations, list):
            raise ValueError("invalid_beacon_relation_proposals")
        for proposed in relations:
            judge = verdict.get("judge")
            if (
                not isinstance(judge, str)
                or not judge
                or not isinstance(proposed, dict)
                or not isinstance(proposed.get("evidence"), dict)
                or not isinstance(proposed.get("target_id"), str)
                or type(proposed.get("target_version")) is not int
                or not isinstance(proposed.get("relation"), str)
                or proposed["relation"] not in RELATIONS
                or not isinstance(proposed.get("scope"), list)
            ):
                raise ValueError("invalid_beacon_relation_proposals")
            proposal: _Proposal = {
                "target_id": proposed["target_id"],
                "target_version": proposed["target_version"],
                "relation": proposed["relation"],
                "scope": proposed["scope"],
            }
            _, votes = groups.setdefault(canonical(proposal), (proposal, {}))
            votes[judge] = proposed["evidence"]
    for _, (proposal, evidence) in sorted(groups.items()):
        rid = "rel_" + hashlib.sha256(canonical([candidate["id"], candidate["version"], proposal]).encode("utf-8")).hexdigest()[:32]
        yield rid, proposal, evidence


def _stored_receipt(c: RelationRecords, candidate: dict[str, object], rid: str, proposed: _Proposal) -> dict[str, object]:
    source_id, version = candidate["id"], candidate["version"]
    if not isinstance(source_id, str) or type(version) is not int:
        raise ValueError("invalid_beacon_relation_reference")
    row = c.recorded_verdict(rid, source_id, version, proposed["target_id"], proposed["target_version"], proposed["relation"], canonical(proposed["scope"]))
    if row is None:
        raise ValueError("beacon_relation_receipt_unavailable")
    evidence = json.loads(row["evidence_json"])
    if (
        not isinstance(evidence, dict)
        or not evidence
        or any(
            not isinstance(vote, dict)
            or set(vote) != {"candidate_quote", "target_quote", "reason"}
            or any(not isinstance(text, str) or not text.strip() for text in vote.values())
            for vote in evidence.values()
        )
        or row["state"] != ("accepted" if len(evidence) >= 2 else "proposed")
    ):
        raise ValueError("beacon_relation_receipt_invalid_evidence")
    return {"id": rid, "state": row["state"], "relation": proposed["relation"], "target_id": proposed["target_id"], "supporting_judges": sorted(evidence)}


def replay_panel_receipts(candidate: dict, verdicts: list[dict], recorded: list[dict]) -> list[dict]:
    """Resolve the exact relations referenced by the immutable panel event without voting."""
    expected = {rid: proposal for rid, proposal, _ in _panel_relations(candidate, verdicts)}
    if not isinstance(recorded, list) or len(recorded) != len(expected):
        raise ValueError("beacon_relation_receipt_mismatch")
    c = db.beacon_relations_records()
    receipts = []
    for historical in recorded:
        rid = historical.get("id") if isinstance(historical, dict) else None
        proposal = expected.pop(rid, None) if isinstance(rid, str) else None
        if (
            not isinstance(rid, str)
            or proposal is None
            or historical.get("relation") != proposal["relation"]
            or historical.get("target_id") != proposal["target_id"]
        ):
            raise ValueError("beacon_relation_receipt_mismatch")
        stored = _stored_receipt(c, candidate, rid, proposal)
        if historical != stored:
            raise ValueError("beacon_relation_receipt_mismatch")
        receipts.append(stored)
    return receipts


def publish(candidate: dict, verdicts: list[dict]) -> list[dict]:
    """Store the first panel's votes per versioned relation and return its receipt."""
    rows = []
    c = db.beacon_relations_records()
    for rid, proposed, evidence in _panel_relations(candidate, verdicts):
        state = "accepted" if len(evidence) >= 2 else "proposed"
        c.record_first_verdict(
            rid,
            candidate["id"],
            candidate["version"],
            proposed["target_id"],
            proposed["target_version"],
            proposed["relation"],
            canonical(proposed["scope"]),
            canonical(evidence),
            state,
            db.now(),
        )
        rows.append(_stored_receipt(c, candidate, rid, proposed))
    return rows


def restrictions(artifacts: dict[str, dict], facts: dict) -> tuple[dict[str, list[dict]], list[dict], list[tuple[str, str]]]:
    """Return scoped exclusions and uncertainty, never compose new advice."""
    blocked: dict[str, list[dict]] = {}
    trace: list[dict] = []
    edges: list[tuple[str, str]] = []
    targets: tuple[str, ...]
    for row in db.beacon_relations_records().accepted():
        source, target = artifacts.get(row["src"]), artifacts.get(row["dst"])
        if not source or not target or source["version"] != row["src_version"] or target["version"] != row["dst_version"]:
            continue
        source_contract = beacon.validate_metadata(json.loads(source["beacon_json"]))
        scope = [beacon.evaluate_condition(c, facts) for c in json.loads(row["scope_json"]) + source_contract["pre"]]
        state = "false" if any(x["state"] == "false" for x in scope) else "unknown" if any(x["state"] == "unknown" for x in scope) else "true"
        trace.append({"id": row["id"], "src": row["src"], "dst": row["dst"], "relation": row["relation"], "scope_state": state, "scope_checks": scope})
        if state == "false":
            continue
        if row["relation"] == "conflict":
            targets = (row["src"], row["dst"])
            reason = "accepted_scoped_conflict" if state == "true" else "unknown_conflict_scope"
        elif row["relation"] in {"refines", "exception", "supersedes"}:
            targets, reason = (row["dst"],), "scoped_refinement" if state == "true" else "unknown_refinement_scope"
        elif row["relation"] == "duplicate":
            targets, reason = (row["src"],), "scoped_duplicate" if state == "true" else "unknown_duplicate_scope"
        else:
            targets, reason = (), "alternative"
        for aid in targets:
            blocked.setdefault(aid, []).append({"reason": reason, "relation_id": row["id"], "state": state})
        if state == "true" and row["relation"] != "conflict":
            edges.append((row["src"], row["dst"]))
    return blocked, trace, edges


def snapshot() -> list[dict]:
    """Export persisted beacon relations in stable order."""
    return db.beacon_relations_records().snapshot()


def restore(rows: list[dict]) -> None:
    """Restore the verified snapshot within the caller's transaction."""
    db.beacon_relations_records().restore(rows)
