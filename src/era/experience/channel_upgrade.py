"""Review a channel-only address projection without rewriting admitted artifacts or their dependencies."""

from __future__ import annotations

import json
from ..core.channel_keys import PREFIX, channel_key
from ..core.situation_schema import DUAL_SCHEMA
from ..foundation.runtime_io import digest, canonical, is_sha256
from ..storage import database as db
from ..storage.core_memory import MemoryRows
from .beacon import validate_metadata
from .beacon_addressing import resolve_address
from ..foundation.config import READABLE_ARTIFACT_STATUSES


def _fingerprint(row: dict) -> str:
    return digest([row.get(k) for k in ("id", "version", "body", "class_key", "env", "beacon_json")])


def project(row: dict, entry: dict) -> dict:
    """Rebuild from the approved card, replacing only named, grounded address terms."""
    if entry["version"] != row["version"] or entry["source"] != _fingerprint(row):
        raise ValueError("address_source_changed")
    meta = validate_metadata(json.loads(row["beacon_json"]))
    labels = meta["address"]["constraints"]
    existing = meta.pop("channel_evidence", [])
    bindings = {channel_key(r): r for r in existing}
    for item in entry["annotations"]:
        phrase = item["constraint"]
        if phrase not in labels or phrase.startswith(PREFIX) or phrase in bindings:
            raise ValueError("invalid_address_mapping")
        channel_key(item)
        bindings[phrase] = item
    meta["address"]["constraints"] = [bindings.get(t, t) for t in labels]
    return validate_metadata(meta)


def _identity(meta: dict, row: dict) -> tuple:
    return (row.get("class_key"), row.get("env"), meta["address"]["goal"], meta["address"]["relation"])


def _compare(before: dict, after: dict, aid: str) -> dict:
    def selected(query: dict, metadata: dict) -> list[str]:
        situation = dict(query["address"], encoding_evidence={"schema": DUAL_SCHEMA})
        return resolve_address(situation, metadata)["artifact_ids"]

    return {
        "literal_before": selected(before[aid], before),
        "literal_after": selected(before[aid], after),
        "typed_before": selected(after[aid], before),
        "typed_after": selected(after[aid], after),
    }


def preview(rows: dict, decisions: list, active: dict) -> dict:
    """Propose exact matches only, compare both protocols and report unresolved terms individually."""
    if not isinstance(decisions, list):
        raise ValueError("address_decisions_list_required")
    owner: dict[tuple, dict] = {}
    for decision in decisions:
        if not isinstance(decision, dict) or set(decision) != {"id", "version", "constraint", "channel", "mode"}:
            raise ValueError("invalid_address_decision")
        item = {k: decision[k] for k in ("constraint", "channel", "mode")}
        channel_key(item)
        aid = decision["id"]
        key = (aid, decision["version"], item["constraint"])
        if not isinstance(aid, str) or type(decision["version"]) is not int or key in owner:
            raise ValueError("invalid_address_decision")
        owner[key] = item
    before: dict[str, dict] = {}
    known: dict[tuple, set[tuple]] = {}
    for aid, row in rows.items():
        meta = project(row, active[aid]) if aid in active else validate_metadata(json.loads(row["beacon_json"]))
        before[aid] = meta
        for r in meta.get("channel_evidence", []):
            term = " ".join(r["constraint"].casefold().split())
            known.setdefault((_identity(meta, row), term), set()).add((" ".join(r["channel"].casefold().split()), r["mode"]))
    pending = []
    changes = {}
    after = dict(before)
    for aid, meta in before.items():
        row = rows[aid]
        terms = [x for x in meta["address"]["constraints"] if not x.startswith(PREFIX)]
        chosen = []
        for term in terms:
            base = dict(id=aid, version=row["version"], constraint=term)
            manual = owner.pop((aid, row["version"], term), None)
            options = known.get((_identity(meta, row), term), set())
            if manual:
                chosen.append(manual)
            elif len(options) == 1:
                name, mode = next(iter(options))
                chosen.append(dict(channel=name, mode=mode, constraint=term))
            else:
                pending.append(
                    {**base, "goal": meta["address"]["goal"], "relation": meta["address"]["relation"], "options": sorted([list(p) for p in options])}
                )
        if chosen:
            previous = active.get(aid, {}).get("annotations", [])
            entry = dict(version=row["version"], source=_fingerprint(row), annotations=previous + chosen)
            after[aid] = project(row, entry)
            changes[aid] = entry
    if owner:
        raise ValueError("address_decision_outside_inventory")
    comparison = {aid: _compare(before, after, aid) for aid in changes}
    if any(aid not in comparison[aid]["typed_after"] for aid in changes):
        raise ValueError("address_preview_unreachable")
    return dict(cards=len(rows), pending=pending, changes=changes, comparison=comparison)


def record(store: MemoryRows, revision: str) -> dict:
    """Read an immutable, checksum-verified snapshot; the empty revision means original addresses."""
    if not revision:
        return {"entries": {}}
    if not is_sha256(revision):
        raise ValueError("invalid_address_revision")
    encoded = store.address_record(revision)
    if not encoded:
        raise ValueError("missing_address_revision")
    doc = json.loads(encoded)
    if digest(doc) != revision or doc.get("schema") != "channel-index-v1":
        raise ValueError("address_revision_mismatch")
    return doc


def _plan(store: MemoryRows, owner: str, parent: str, decisions: list) -> dict:
    sections = store.section_ids()
    rows = {}
    excluded = []
    for aid, row in store.graph_artifacts().items():
        if row["retired"] or row["status"] not in READABLE_ARTIFACT_STATUSES:
            continue
        if aid in sections or row.get("beacon_json") in ("{}", None, ""):
            excluded.append(aid)
            continue
        rows[aid] = row
    original = record(store, parent)["entries"]
    current = {a: r for a, r in original.items() if a in rows and r["source"] == _fingerprint(rows[a])}
    report = preview(rows, decisions, current)
    entries = {**current, **report["changes"]}
    return dict(
        schema="channel-index-v1",
        owner=owner,
        parent=parent,
        decisions=decisions,
        entries=entries,
        excluded=excluded,
        source=digest({k: _fingerprint(v) for k, v in rows.items()}),
        **report,
    )


def manage(owner: str, action: str, *, decisions: list | None = None, plan: dict | None = None, approval: str | None = None) -> dict:
    """Prepare a fresh owner plan, activate its exact digest, or roll back the approved head atomically."""
    with db.atomic():
        store = db.memory_rows()
        head = store.address_head(lock=action in ("apply", "rollback"))
        if action in ("inventory", "preview"):
            doc = _plan(store, owner, head, decisions if decisions is not None else [])
            return {"revision": digest(doc), "plan": doc}
        if not approval or not is_sha256(approval):
            raise ValueError("address_revision_approval_required")
        if action == "rollback":
            doc = record(store, approval)
            if doc["owner"] != owner or head not in (approval, doc["parent"]):
                raise ValueError("address_rollback_conflict")
            if head == doc["parent"]:
                return {"status": "already_restored", "revision": head}
            store.move_address_head(doc["parent"])
            db.log("address.rollback", approval, {"restored": doc["parent"]})
            return {"status": "restored", "revision": doc["parent"]}
        if action != "apply" or not isinstance(plan, dict) or digest(plan) != approval or plan.get("owner") != owner:
            raise ValueError("address_plan_not_approved")
        if head == approval:
            record(store, head)
            return {"status": "already_applied", "revision": head}
        if head != plan.get("parent") or digest(_plan(store, owner, head, plan.get("decisions", []))) != approval:
            raise ValueError("address_plan_changed")
        if not plan["changes"]:
            return {"status": "unchanged", "revision": head}
        store.move_address_head(approval, canonical(plan))
        db.log("address.activate", approval, {"previous": head, "changes": len(plan["changes"])})
        return {"status": "applied", "revision": approval}
