"""Condense repeatedly co-applied verified artifacts into a compact procedural skill with the strong model. Condensation creates a new review candidate, preserves its sources and records their relationships. Selection and application still use the ordinary budget and admission checks."""

from __future__ import annotations

import json
from collections import Counter

from ..foundation import domain_settings, config
from ..storage import database as db
from ..models import llm
from . import memory, operations, mutation_ops
from .provenance import WITHDRAWN_STATUSES

# Imported names are re-exported: they are this module's public surface.
from .condense_stage import (
    CONDENSE_SYSTEM,
    STAGE_POLICY as STAGE_POLICY,
    _compatible as _compatible,
    pending_groups as pending_groups,
    run_stage,
    stage_candidates,
    validate_selection as validate_selection,
)


def min_co_applied() -> int:
    """Return the configured minimum of joint verified applications."""
    return int(domain_settings.current().min_co_applied)


MAX_PER_TICK = 2  # Condensation uses the stronger model; bound its calls per tick.


def candidates(limit: int = MAX_PER_TICK) -> list[dict]:
    """Find pairs of artifacts repeatedly applied together in verified successful borrows. Omit groups already connected to a condensation."""
    if operations.held_out() or limit <= 0:
        return []
    if _addressed_policy():
        return [group for group in stage_candidates() if not group["reason"]][:limit]
    store = db.condense_records()
    pair_cnt: Counter = Counter()
    for r in store.successful_borrows():
        try:
            ids = sorted(set(json.loads(r["applied_ids"] or "[]")))
        except ValueError:
            continue
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pair_cnt[(ids[i], ids[j])] += 1
    groups: list[dict] = []
    seen: set = set()
    minimum = min_co_applied()
    for (a, b), n in pair_cnt.most_common():
        if n < minimum or a in seen or b in seen:
            continue
        arts = []
        for aid in (a, b):
            row = store.eligible_source(aid, config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON)
            used = store.live_condensate(aid, *WITHDRAWN_STATUSES)
            if row and not used:
                arts.append(dict(row))
        if len(arts) == 2 and (arts[0]["class_key"], arts[0]["env"]) == (arts[1]["class_key"], arts[1]["env"]):
            groups.append({"artifacts": arts, "co_applied": n})
            seen.update((a, b))
        if len(groups) >= limit:
            break
    return groups


def _prepare_group(group: dict, operation_id: str = "") -> dict | None:
    """Prepare one compact skill from the source group with a single strong-model call."""
    from . import judges

    if operations.held_out():
        return None
    arts = group["artifacts"]
    from .long_experience import LONG_THRESHOLD

    if any(len(a["body"]) > LONG_THRESHOLD for a in arts):
        db.log("конденсация.отказ", "", {"причина": "large_document_requires_bounded_evolution", "источники": [a["id"] for a in arts]})
        return None
    # The new skill inherits the union of its sources' machine-checkable preconditions.
    # An unreadable source condition would silently widen the condensate, so refuse before paying.
    pre: dict[str, dict] = {}
    for a in arts:
        try:
            conditions = json.loads(a["pre_json"] or "[]")
            if not isinstance(conditions, list) or not all(isinstance(d, dict) for d in conditions):
                raise ValueError("invalid_pre")
        except ValueError:
            db.log("конденсация.отказ", "", {"причина": "invalid_source_preconditions", "источники": [a["id"]]})
            return None
        for d in conditions:
            pre.setdefault(json.dumps(d, sort_keys=True, ensure_ascii=False), d)
    cls = arts[0]["class_key"]
    env = arts[0]["env"]
    src_txt = "\n\n".join(f"[{a['id']} {a['kind']} v{a['version']}] {a['title']}\n{a['body']}\nconditions: {a['preconditions'] or 'none'}" for a in arts)
    out = llm.ask_role_json(
        "condense",
        "strong",
        CONDENSE_SYSTEM,
        f"Class: {cls}\nEnvironment: {env}\nJoint verified applications: {group['co_applied']}\n\nSources:\n{src_txt}",
        model=config.role_models().foundation,
    )
    if out.get("insufficient"):
        db.log("конденсация.отказ", cls, {"причина": "insufficient_evidence", "источники": [a["id"] for a in arts]})
        return None
    title = str(out.get("title", "")).strip()[:200]
    body = str(out.get("body", "")).strip()
    if not title or not body:
        return None
    # Reject a condensation larger than its source material because it would cost more to deliver.
    if len(body) >= sum(len(a["body"]) for a in arts):
        db.log("конденсация.отказ", cls, {"причина": "конденсат не короче источников"})
        return None
    # Inherit the first source's subnet by label, since local identifiers may differ.
    sub_label = ""
    if arts[0].get("subnet_id"):
        row = db.condense_records().subnet_label(arts[0]["subnet_id"])
        sub_label = row["label"] if row else ""
    sources = [a["id"] for a in arts]
    with db.atomic():
        for original in arts:
            current = db.condense_records().artifact(original["id"])
            if (
                not current
                or dict(current) != original
                or current["retired"]
                or current["status"] not in (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON)
            ):
                raise ValueError("condensation_source_changed")
        db.ensure_author("era-condenser", "энкодер-конденсации", "system")
        aid = memory.create_artifact(
            "skill",
            cls,
            env,
            title,
            body,
            str(out.get("preconditions", "")).strip(),
            "era-condenser",
            config.ST_NEW,
            pre=list(pre.values()),
            subnet=sub_label,
            origin="конденсат",
        )
        if operation_id:
            operations.checkpoint(operation_id, "candidate", {"candidate_id": aid, "candidate_sources": sources})
    verdicts = judges.prepare_panel(
        aid, journal=f"конденсат из {len(arts)} проверенных источников, {group['co_applied']} совместных применений", fail_closed=True
    )
    return {"artifact_id": aid, "sources": sources, "class_key": cls, "verdicts": verdicts}


def _apply_group(prepared: dict) -> dict:
    from . import judges, weights

    aid = prepared["artifact_id"]
    panel = judges.apply_panel(aid, prepared["verdicts"])
    for source in prepared["sources"]:
        weights.link(source, aid, "condensed_into")
    db.log("конденсация.создан", aid, {"класс": prepared["class_key"], "источники": prepared["sources"], "панель": panel.get("status")})
    return {"artifact_id": aid, "sources": prepared["sources"], "panel": panel}


def condense_group(group: dict) -> dict | None:
    """Prepare and apply one eligible source group under the configured policy."""
    if _addressed_policy():
        raise ValueError("addressed_condensation_requires_durable_stage_use_run")
    prepared = _prepare_group(group)
    if prepared is None:
        return None
    with db.atomic():
        return _apply_group(prepared)


def tick(limit: int = MAX_PER_TICK) -> list[dict]:
    """Legacy heartbeat entry; interrupted mutations never masquerade as n=0."""
    if _addressed_policy():
        result = run(limit)
        if result.get("operation_state") in ("unknown", "failed", "pending"):
            raise RuntimeError("addressed_condensation_stage_incomplete: " + result["operation_state"])
        return result["created"]
    done = []
    for g in candidates(limit):
        r = condense_group(g)
        if r:
            done.append(r)
    return done


def _result(limit: int, done: list[dict], *, complete: bool, skipped: int = 0) -> dict:
    return {
        "requested": limit,
        "created": done,
        "n": len(done),
        "quality_accepted_n": sum(r["panel"]["votes_accept"] >= 2 for r in done),
        "panel_complete": complete,
        "evaluation_complete": complete,
        "mutation_status": "evaluated" if complete else "not_started",
        "deployed": False,
        "skipped_groups": skipped,
    }


def run(limit: int = MAX_PER_TICK, operation_id: str = "") -> dict:
    """Evaluate eligible consolidation groups within the requested limit and return the operation outcome."""
    requested = max(0, min(int(limit or 0), 10))
    if _addressed_policy():
        if operations.held_out() or not requested:
            return {**_result(requested, [], complete=False), "reason": "frozen_profile" if operations.held_out() else "zero_limit"}
        # The autonomous public entry and heartbeat use the same empirical,
        # exact-version, provenance-preserving path as an explicit consolidation request.
        # Explicit legacy mode remains available for old receipt diagnostics.
        stage_id = "maintenance:" + (operation_id or db.new_id("condense"))
        stage = run_stage(stage_id, {"max_groups": requested})
        if stage.get("operation_state") != "completed":
            return {**_result(requested, [], complete=False), **stage}
        made = [{**item, "sources": [ref[0] for ref in item["source_refs"]]} for item in stage["created"]]
        return {
            **stage,
            **_result(requested, made, complete=stage["evaluation_complete"], skipped=len(stage["deferred"])),
            "condensation_protocol": "addressed-empirical-v1",
        }

    def abort(saved: dict) -> dict:
        cid = saved.get("candidate_id")
        mutation_ops.quarantine_artifact(cid)
        if cid and db.condense_records().linked_candidate(cid):
            raise RuntimeError("incomplete condensation already published links")
        result = _result(requested, saved.get("completed_groups", []), complete=False, skipped=saved.get("skipped_groups", 0))
        result["candidate_id"] = cid
        return result

    def work(oid: str) -> dict:
        groups = candidates(requested)
        done: list[dict] = []
        skipped = 0
        if not groups:
            with db.atomic():
                return mutation_ops.finish(oid, _result(requested, done, complete=False))
        for index, group in enumerate(groups):
            prepared = _prepare_group(group, oid)
            with db.atomic():
                if prepared is not None:
                    done.append(_apply_group(prepared))
                else:
                    skipped += 1
                if oid:
                    operations.checkpoint(
                        oid, "groups_completed", {"candidate_id": None, "candidate_sources": [], "completed_groups": done, "skipped_groups": skipped}
                    )
                if index == len(groups) - 1:
                    # Last group's publication and the complete receipt commit
                    # together. Earlier groups have atomic stage checkpoints.
                    return mutation_ops.finish(oid, _result(requested, done, complete=bool(done), skipped=skipped))

        raise RuntimeError("condensation_groups_changed_during_processing")

    return mutation_ops.run("condense", {"limit": limit}, work, abort, operation_id)


def _addressed_policy() -> bool:
    from . import practice

    return practice.protocol() == practice.PROTOCOL
