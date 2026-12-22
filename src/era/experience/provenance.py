"""Exact derivative lineage, separate from dependencies needed at execution.

Read checks are deterministic. Changes can restrict only the affected scope;
new candidate versions never silently rewrite an accepted derived skill.
"""

from __future__ import annotations
from ..storage.pg import PgConnection as Connection, Row

import json

from ..foundation import config

WITHDRAWN_STATUSES = ("отозван", config.ST_REJECTED, config.ST_QUARANTINE)


def attach(derived_id: str, sources: list[dict], *, obligations: list[dict]) -> None:
    """Bind a derived skill to its exact source versions and obligation mapping, rejecting cycles."""
    from ..storage import database as db
    from . import practice, operations

    if operations.held_out():
        raise ValueError("frozen profile cannot publish lineage")
    c = db.provenance_records()
    target = c.artifact(derived_id)
    if not target or target["kind"] != "skill" or not isinstance(obligations, list) or not obligations:
        raise ValueError("derived skill and obligation mapping required")
    if not isinstance(sources, list) or not 2 <= len(sources) <= 5:
        raise ValueError("bounded source group required")
    ids = {s["id"] for s in sources}
    if len(ids) != len(sources) or derived_id in ids:
        raise ValueError("duplicate or cyclic lineage")
    _validate_obligations(obligations, ids)
    with db.atomic():
        # Cycle detection follows provenance only; no conflation with execution deps.
        frontier, seen = list(ids), set()
        while frontier:
            current = frontier.pop()
            if current == derived_id:
                raise ValueError("cyclic lineage")
            if current in seen:
                continue
            seen.add(current)
            frontier.extend(r[0] for r in c.source_ids(current))
        saved_ids = {r[0] for r in c.source_ids(derived_id)}
        if saved_ids and saved_ids != ids:
            raise ValueError("immutable lineage publication conflict")
        now = db.now()
        for source in sources:
            live = c.artifact(source["id"])
            if not live or live["version"] != source["version"] or source_revision(dict(live)) != source_revision(source):
                raise ValueError("source changed before lineage publication")
            if not within_window(live, now):
                raise ValueError("source outside validity window")
            covered = [o for o in obligations if source["id"] in o["sources"]]
            if not covered:
                raise ValueError("unused source in claimed derivation")
            values = (
                derived_id,
                source["id"],
                source["version"],
                practice.content_hash(source),
                practice.canonical(covered),
                practice.canonical(json.loads(source.get("beacon_json") or "{}").get("pre", [])),
                db.now(),
            )
            old = c.existing_source(derived_id, source["id"])
            if old and tuple(old) != values[:6]:
                raise ValueError("immutable lineage publication conflict")
            if not old:
                c.insert_source(*values)
                c.insert_source_snapshot(derived_id, source["id"], practice.canonical(source))


def within_window(source: dict | Row, now: float) -> bool:
    """Check whether the supplied instant is inside the source validity window."""
    return (source["valid_from"] is None or source["valid_from"] <= now) and (source["valid_until"] is None or now < source["valid_until"])


def withdrawn_or_expired(source: dict | Row, now: float) -> bool:
    """Check whether a source was withdrawn or its validity has ended."""
    return source["status"] in WITHDRAWN_STATUSES or source["valid_until"] is not None and source["valid_until"] < now


def lineage_ids(c: Connection) -> set[str]:
    """List artifact IDs participating in persisted derivation records."""
    from ..storage.core_memory import MemoryRows

    return MemoryRows(c).lineage_ids()


def _validate_obligations(obligations: list[dict], ids: list[str] | set[str]) -> None:
    obligation_ids = set()
    for obligation in obligations:
        if (
            not isinstance(obligation, dict)
            or set(obligation) != {"id", "text", "sources"}
            or not isinstance(obligation["id"], str)
            or not obligation["id"].strip()
            or not obligation["text"]
            or not isinstance(obligation["sources"], list)
            or not obligation["sources"]
            or not set(obligation["sources"]).issubset(ids)
        ):
            raise ValueError("each obligation needs exact source mapping")
        if obligation["id"] in obligation_ids:
            raise ValueError("duplicate derivation obligation id")
        obligation_ids.add(obligation["id"])


def _scope_applies(scope: list[dict], state: dict | None) -> bool:
    if not scope or state is None:
        return True
    from . import beacon

    facts = beacon._fact_keys(state.get("facts", state))
    return all(beacon.evaluate_condition(cond, facts)["state"] != "false" for cond in scope)


def is_usable(artifact_id: str, state: dict | None = None, *, now: float | None = None, _trail: tuple[str, ...] = ()) -> dict:
    """Check the artifact and its source lineage against restrictions and the requested situation."""
    from ..storage import database as db
    from . import practice

    c = db.provenance_records()
    from . import lifecycle

    if artifact_id in _trail:
        return {"usable": False, "state": "needs_review", "reasons": [{"reason": "cyclic_lineage"}]}
    reasons = lifecycle.artifact_restrictions(artifact_id, state)
    from . import weights

    now = weights.effective_time() if now is None else now
    for row in c.sources(artifact_id):
        source = c.artifact(row["source_id"])
        section_invalid = False
        if source:
            from . import long_experience

            try:
                long_experience.section_reference(source["id"])
            except ValueError:
                section_invalid = True
        snapshot = c.source_snapshot(artifact_id, row["source_id"])
        scope_changed = not snapshot or not source or _functional_scope(json.loads(snapshot[0])) != _functional_scope(dict(source))
        invalid = (
            scope_changed
            or not source
            or source["version"] != row["source_version"]
            or practice.content_hash(dict(source)) != row["source_sha256"]
            or source["retired"]
            or source["status"] in WITHDRAWN_STATUSES
            or not within_window(source, now)
            or section_invalid
        )
        reviews = c.reviews(artifact_id, row["source_id"])
        resolutions = [r for r in reviews if r["state"] == "resolved"]
        resolution = next((json.loads(r["resolution_json"]) for r in resolutions if _scope_applies(json.loads(r["scope_json"]), state)), None)
        # A reviewed keep is bound to current source hash and explicit rationale.
        allowed = bool(
            resolution
            and resolution.get("decision") in ("keep", "restrict", "new_version")
            and source
            and resolution.get("source_sha256") == practice.content_hash(dict(source))
            and resolution.get("source_revision") == source_revision(dict(source))
        )
        if section_invalid:
            reasons.append({"source_id": row["source_id"], "reason": "source_section_integrity_failure"})
            allowed = False
        # A revision-bound scoped restriction leaves the independently valid
        # complement usable. Unknown facts never prove that complement.
        restrictions = [
            json.loads(r["resolution_json"]) for r in resolutions if json.loads(r["resolution_json"]).get("decision") in ("restrict", "withdraw", "new_version")
        ]
        for restriction in restrictions:
            if source and restriction.get("source_revision") == source_revision(dict(source)):
                blocked = restriction.get("restricted_scope", [])
                if _scope_applies(blocked, state):
                    reasons.append({"source_id": row["source_id"], "reason": "restricted_scope"})
                else:
                    allowed = True
        if source and not within_window(source, now):
            allowed = False
        if source and _scope_applies(json.loads(row["scope_json"]), state):
            upstream = is_usable(source["id"], state, now=now, _trail=(*_trail, artifact_id))
            if not upstream["usable"]:
                reasons.append({"source_id": row["source_id"], "reason": "upstream_needs_review"})
        if invalid and not allowed and _scope_applies(json.loads(row["scope_json"]), state):
            reasons.append({"source_id": row["source_id"], "reason": "source_unavailable_or_invalid"})
    for row in c.open_reviews(artifact_id):
        if _scope_applies(json.loads(row["scope_json"]), state):
            reasons.append({"source_id": row["source_id"], "review_id": row["id"], "reason": row["reason"]})
    return {"usable": not reasons, "state": "needs_review" if reasons else "valid", "reasons": reasons}


def _functional_scope(source: dict) -> dict:
    return {"class_key": source.get("class_key"), "env": source.get("env"), "pre": json.loads(source.get("pre_json") or "[]")}


def source_revision(source: dict) -> str:
    """Digest the source content, scope, validity and lifecycle status for later comparisons."""
    from . import practice

    return practice.digest(
        {
            "content": practice.content_hash(source),
            "scope": _functional_scope(source),
            **{k: source.get(k) for k in ("id", "version", "status", "retired", "valid_from", "valid_until")},
        }
    )


def source_diff(before: dict, after: dict, obligations: list[dict]) -> dict:
    """Exact field/contract diff; semantic text changes remain review-required."""
    from . import practice

    fields = ("kind", "class_key", "env", "body", "preconditions", "valid_from", "valid_until")
    changed = [k for k in fields if before.get(k) != after.get(k)]
    if json.loads(before.get("pre_json") or "[]") != json.loads(after.get("pre_json") or "[]"):
        changed.append("pre_json")
    old_contract = json.loads(before.get("beacon_json") or "{}")
    new_contract = json.loads(after.get("beacon_json") or "{}")
    contract_changed = [k for k in sorted(set(old_contract) | set(new_contract)) if old_contract.get(k) != new_contract.get(k)]
    changed += ["beacon." + k for k in contract_changed]
    affected = []
    for obligation in obligations:
        oid = obligation["id"]
        if any(k in changed for k in ("body", "kind", "class_key", "env", "preconditions", "pre_json", "valid_from", "valid_until")):
            affected.append(oid)
        elif contract_changed:
            # Unknown/hand-authored obligation IDs are conservatively included.
            matching = [k for k in ("pre", "post", "dependencies") if ":" + k + ":" in oid]
            if not matching or "observations" in contract_changed or any(k in contract_changed for k in matching):
                affected.append(oid)
    return {
        "changed_fields": changed,
        "affected_obligations": sorted(set(affected)),
        "semantic_projection_equal": not changed,
        "before_sha256": practice.content_hash(before),
        "after_sha256": practice.content_hash(after),
    }


def notify_source_change(
    source_id: str, *, reason: str, affected_obligations: list[str] | None = None, scope: list[dict] | None = None, replacement_id: str | None = None
) -> list[str]:
    """Call inside the source update transaction; no model or implicit rewrite."""
    from ..storage import database as db
    from . import practice, operations

    if operations.held_out():
        raise ValueError("frozen profile cannot change lineage validity")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("change rationale required")
    affected = set(affected_obligations or [])
    scope = scope or []
    c, ids = db.provenance_records(), []
    live = c.artifact(source_id)
    revision = source_revision(dict(live)) if live else None
    with db.atomic():
        for row in c.dependants(source_id):
            obligations = json.loads(row["obligations_json"])
            if affected and not affected.intersection(o["id"] for o in obligations):
                continue
            rid = "drv_" + practice.digest([row["derived_id"], source_id, reason, sorted(affected), scope, revision, replacement_id])[:32]
            c.insert_review(
                rid, row["derived_id"], source_id, "needs_review", reason, practice.canonical(sorted(affected)), practice.canonical(scope), "{}", db.now()
            )
            ids.append(rid)
            from . import lifecycle

            lifecycle.enqueue_source(rid, replacement_id=replacement_id)
    return ids


def resolve(
    review_id: str,
    *,
    decision: str,
    reason: str,
    evidence: dict | list | str | int | float | bool | None,
    restricted_scope: list[dict] | None = None,
    candidate_id: str | None = None,
    expected_revision: str | None = None,
) -> dict:
    """Record an explicit decision for a source review and, when supplied, verify its expected revision."""
    from ..storage import database as db
    from . import practice, operations

    if operations.held_out() or decision not in ("keep", "withdraw", "restrict", "new_version") or not reason or not evidence:
        raise ValueError("explicit supported review decision required")
    with db.atomic():
        c = db.provenance_records()
        row = c.review(review_id)
        if not row:
            raise ValueError("derivation review not found")
        source = c.artifact(row["source_id"])
        revision = source_revision(dict(source)) if source else None
        if expected_revision is not None and expected_revision != revision:
            raise ValueError("source changed after lifecycle review")
        if decision == "keep" and not source:
            raise ValueError("missing source cannot be retained by assertion")
        if restricted_scope:
            from . import beacon

            for condition in restricted_scope:
                beacon.validate_condition(condition)
        if decision == "restrict" and not restricted_scope:
            raise ValueError("nonempty restriction scope required")
        if decision == "new_version":
            candidate = c.artifact(candidate_id)
            if not candidate or candidate["supersedes"] != row["derived_id"] or candidate["status"] != "верифицированный":
                raise ValueError("accepted exact successor required")
        resolution = {
            "decision": decision,
            "reason": reason,
            "evidence": evidence,
            "source_sha256": practice.content_hash(dict(source)) if source else None,
            "source_revision": revision,
            **({"restricted_scope": restricted_scope or json.loads(row["scope_json"])} if decision in ("restrict", "withdraw", "new_version") else {}),
            **({"candidate_id": candidate_id} if decision == "new_version" else {}),
        }
        if row["state"] == "resolved":
            if json.loads(row["resolution_json"]) != resolution:
                raise ValueError("review replay decision conflict")
            return resolution
        c.resolve_review("resolved", practice.canonical(resolution), review_id)
        return resolution


def snapshot() -> dict[str, list[dict]]:
    """Export persisted source bindings, source snapshots and review records."""
    from ..storage import database as db

    return db.provenance_records().snapshot()


def restore(payload: dict[str, list[dict]]) -> None:
    """Restore the verified snapshot within the caller's transaction."""
    from ..storage import database as db

    db.provenance_records().restore(payload)
