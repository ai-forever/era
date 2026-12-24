"""Report work, admit experience candidates, and close active borrows."""

from __future__ import annotations

import json
from contextlib import nullcontext
from . import borrows, fa, judges, memory, novelty, operations, weights
from ..foundation import config
from ..foundation.failure_codes import error_detail
from ..storage import database as db


def _j(x: object) -> str:
    return json.dumps(x, ensure_ascii=False, indent=1)


def _report_beacon_binding(agent_id: str, task_id: str) -> tuple[dict | None, dict | None]:
    """Restore typing context from hashed delivered bytes, never caller prose."""
    from . import beacon, practice

    rows = db.task_reports().closed_borrows(task_id, agent_id)
    if not rows or not any(r["practice_protocol"] == practice.PROTOCOL for r in rows):
        return memory.current_situation(), None
    if rows[0]["practice_protocol"] != practice.PROTOCOL:
        raise ValueError("mixed_report_practice_protocol")
    receipt = borrows.delivery_receipt(rows[0]["id"])
    payload, request = receipt["payload"], receipt["request"]
    saved = payload.get("selection_trace", {}).get("situation")
    if (
        payload.get("practice_protocol") != practice.PROTOCOL
        or request.get("practice_protocol") != practice.PROTOCOL
        or not isinstance(saved, dict)
        or beacon.normalize_situation(request.get("situation")) != beacon.normalize_situation(saved)
    ):
        raise ValueError("addressed_report_situation_binding_mismatch")
    situation = beacon.normalize_situation(saved)
    active = memory.current_situation()
    if active is not None and beacon.normalize_situation(active) != situation:
        raise ValueError("addressed_report_scope_disagrees_with_delivery")
    return situation, {
        "borrow_id": rows[0]["id"],
        "delivery_sha256": receipt["payload_sha256"],
        "situation_sha256": practice.digest(saved),
        "protocol": practice.PROTOCOL,
    }


def era_report_work(
    agent_id: str,
    task_id: str,
    journal: str,
    result: str,
    new_experience: str = "",
    learn: bool = True,
    operation_id: str = "",
    new_experiences: list[str] | None = None,
    experience_ids: list[str] | None = None,
) -> str:
    """Record the worker's journal and result, then handle permitted learning and verification. Accepting a report alone does not establish a successful task."""
    situation, binding = _report_beacon_binding(agent_id, task_id)
    with memory.situation_scope(situation) if situation is not None else nullcontext():
        return _report_work(
            agent_id=agent_id,
            task_id=task_id,
            journal=journal,
            result=result,
            new_experience=new_experience,
            learn=learn,
            operation_id=operation_id,
            new_experiences=new_experiences,
            experience_ids=experience_ids,
            _beacon_binding=binding,
        )


def _lesson_origin(verification: dict | None, addressed: bool, reported_outcome: str | None) -> str:
    """Keep local practice of previously delivered cards separate from the source task."""
    if addressed:
        if reported_outcome == "неудача":
            return "гипотеза-из-неудачи"
        return "опыт" if reported_outcome == "успех" else "неподтверждённый-исход"
    return "опыт" if verification and verification.get("verified") is True else "гипотеза-из-неудачи"


def _report_work(
    agent_id: str,
    task_id: str,
    journal: str,
    result: str,
    new_experience: str = "",
    learn: bool = True,
    operation_id: str = "",
    new_experiences: list[str] | None = None,
    experience_ids: list[str] | None = None,
    _beacon_binding: dict | None = None,
) -> str:
    from . import verifier, operations
    from era.experience import worker_context
    from ..models import llm
    from ..core.worker_report import normalize_lessons
    from . import addressed_admission, experience_uploads, long_admission, long_experience

    learn = llm.strict_bool(learn, "learn")
    if not isinstance(new_experience, str):
        raise ValueError("new_experience_not_string")
    if experience_ids:
        if new_experience.strip():
            raise ValueError("experience_inputs_conflict")
        new_experiences = (new_experiences or []) + experience_uploads.collect_report(agent_id, task_id, experience_ids)
    # A large scalar caller receives the same complete, chunked admission.
    if len(new_experience) > long_experience.LONG_THRESHOLD:
        if new_experiences:
            raise ValueError("experience_inputs_conflict")
        new_experiences, new_experience = [new_experience], ""
    if new_experiences is not None:
        normalized = normalize_lessons(new_experiences)
        if new_experience.strip() and new_experiences:
            raise ValueError("experience_inputs_conflict")
    else:
        normalized = []
    # An empty optional list does not disable an existing scalar caller.
    list_mode = new_experiences is not None and not new_experience.strip()
    store = db.task_reports()
    t = store.task(task_id)
    if not t:
        return _j({"error": f"Task not found: {task_id}"})
    a = fa.passport_view(agent_id)
    if not a:
        return _j({"error": f"Agent not found: {agent_id}"})
    if t["agent_id"] and t["agent_id"] != agent_id:
        return _j({"error": f"Task {task_id} is assigned to {t['agent_id']}. The report from {agent_id} was rejected."})
    if not store.has_completed_borrow(task_id, agent_id):
        return _j({"error": "This agent has no closed borrow for the task. Call era_borrow_slice(task_id), then era_close_borrow."})
    legacy_closed = t["status"] == "закрыта" and not store.has_operation(task_id)
    if legacy_closed:
        return _j({"task_id": task_id, "already_reported": True, "note": "A report has already closed this task. The repeat was ignored."})
    authorship = {"author_id": agent_id}
    report_input = {"agent_id": agent_id, "task_id": task_id, "journal": journal, "result": result, "new_experience": new_experience, "learn": learn}
    if _beacon_binding is not None:
        report_input["beacon_delivery"] = _beacon_binding
    if list_mode:
        # Bind the actual input, not its deduplicated projection, to replay.
        report_input["new_experiences"] = new_experiences
    oid, admitted, replay = operations.begin("report", f"report:{task_id}", report_input, operation_id)
    if not admitted:
        return _j(replay)
    # Client input is durable before any paid work; never recover a full
    # result from the legacy 2000-character summary.
    result, journal, new_experience = map(operations.safe, (result, journal, new_experience))
    normalized = normalize_lessons(operations.safe(normalized)) if list_mode else ([new_experience] if new_experience.strip() else [])
    effective_learn = bool(learn and t["learning_allowed"] and not operations.held_out())
    try:
        with (
            llm.call_scope(task_id=task_id, execution_id=oid, operation_id=oid, phase="report") as call,
            worker_context.report_scope(dict(t), agent_id, journal, result, normalized, memory.current_situation()),
        ):
            state = operations.data(oid)
            if not state.get("received"):
                with db.atomic():
                    store.receive(task_id, result, verifier.trim_journal(journal), effective_learn)
                    db.log("работа.принята", task_id, {"агент": agent_id, "operation_id": oid})
                    operations.checkpoint(oid, "received", {"received": True, "learn": effective_learn})
                state = operations.data(oid)
            effective_learn = bool(state["learn"] and not operations.held_out())
            if "verification" not in state:
                ver = verifier.verify_task(
                    task_id,
                    result,
                    journal=journal,
                    learn=effective_learn,
                    promote=False,
                    checkpoint=lambda verdict: operations.checkpoint(oid, "verified", {"verification": verdict}),
                )
                local_complete = ver and ver.get("protocol") == "addressed-v1" and ver.get("status") == "completed"
                # An unresolved practice claim must not erase the task result
                # or block independently verifiable new material from this task.
                if ver and ver.get("verified") is None and not local_complete:
                    ver = {**ver, "practice_status": "pending", "practice_credit": bool(ver.get("learning_applied"))}
                if "verification" not in operations.data(oid):
                    operations.checkpoint(oid, "verified", {"verification": ver})
                state = operations.data(oid)
            ver = state.get("verification")
            addressed = bool(_beacon_binding or (ver and ver.get("protocol") == "addressed-v1"))
            # A local judgement concerns one delivered version, not the source
            # of every new lesson. The closed borrow records the reported outcome.
            source = store.borrow(_beacon_binding["borrow_id"]) if _beacon_binding else None
            origin = _lesson_origin(ver, addressed, source["outcome"] if source else None)
            borrow_permission = store.learning_allowed(ver["borrow_id"]) if ver and ver.get("borrow_id") else False
            can_promote = bool(ver and ver.get("learning_applied") and (not ver.get("borrow_id") or borrow_permission))
            if effective_learn and ver and (ver.get("verified") is True or addressed) and not state.get("promoted"):
                applied = [a["artifact_id"] for a in ver.get("artifact_assessments", [])] if addressed else ver.get("applied_ids", [])
                if can_promote:
                    for aid in dict.fromkeys(applied):
                        memory.maybe_promote(aid)
                operations.checkpoint(oid, "promoted", {"promoted": True})
                state = operations.data(oid)
            if effective_learn and (list_mode or normalized):
                if "candidates" not in state:
                    # Preserve a scalar report interrupted on an earlier build.
                    slots: list[dict] = [{} for _ in normalized]
                    if not list_mode and "spec" in state:
                        slot = {k: state[k] for k in ("spec", "artifact_id", "judgments", "panel") if k in state}
                        if "artifact_id" in slot and "panel" not in slot:
                            slot["candidate_epoch"] = db.judge_records().state_token(slot["artifact_id"])
                        slots = [slot]
                    if not list_mode and "panel" in state:
                        operations.checkpoint(oid, "legacy_publication", {"candidates": slots, "publication_settled": True})
                    else:
                        operations.checkpoint(oid, "candidates_received", {"candidates": slots})
                    state = operations.data(oid)
                # Concurrent writes can invalidate a proposed route. Cached votes
                # cost no new model calls, so the model budget cannot bound this loop.
                attempts = 0
                while not state.get("publication_settled"):
                    if attempts >= 3:
                        raise novelty.CorpusChanged("publication_corpus_unstable")
                    attempts += 1
                    prepared_peers: dict[str, tuple[str, str]] = {}
                    planned: dict[str, dict] = {}
                    comparisons: dict[int, tuple[dict, dict]] = {}
                    replan = False
                    for index, raw_experience in enumerate(normalized):
                        candidate = state["candidates"][index]

                        def save_candidate(stage: str, updates: dict) -> dict:
                            current = operations.data(oid)["candidates"]
                            current[index] = {**current[index], **updates}
                            operations.checkpoint(oid, f"candidate_{index}_{stage}", {"candidates": current})
                            return current[index]

                        if "skipped" in candidate:
                            continue
                        structured_fact = memory.current_situation() is not None and raw_experience.startswith("Type: fact\n")
                        if structured_fact and len(raw_experience) > long_experience.LONG_THRESHOLD:
                            save_candidate("fact_unbound", {"skipped": {"reason": "fact_requires_single_statement"}})
                            continue
                        if memory.current_situation() is not None and len(raw_experience) > long_experience.LONG_THRESHOLD:
                            # Functional section contracts have their own addressed
                            # admission; a document never falls back to legacy typing.
                            if candidate.get("addressed_published"):
                                continue
                            if "addressed_document" in candidate:
                                document = candidate["addressed_document"]
                                now = addressed_admission.document_route(raw_experience, document["parts"], a["class_key"], a["env"], prepared_peers)
                                if now["novelty"] != document.get("novelty", "related"):
                                    with db.atomic():
                                        # An unpublished source may now require review. Keep its old rows
                                        # and the immutable FA calls, but never activate this staging set.
                                        repo = db.judge_records()
                                        for aid, draft in repo.lock_panel(candidate.get("addressed_artifact_ids", [])).items():
                                            if (
                                                draft["status"] != config.ST_NEW
                                                or draft["panel_epoch"] != candidate["section_epochs"][aid]
                                                or repo.has_verdict(aid)
                                            ):
                                                raise ValueError("stale_publication_member")
                                            db.artifact_writes().retire(aid)
                                        old = operations.data(oid)["candidates"]
                                        old[index] = {"addressed_admission": {**candidate["addressed_admission"], "parts": []}}
                                        operations.checkpoint(oid, "source_replan", {"candidates": old})
                                        candidate = old[index]
                            if "addressed_document" not in candidate:
                                prepared = addressed_admission.admit_addressed(
                                    raw_experience, a["class_key"], a["env"], journal, origin, candidate, save_candidate, peers=prepared_peers
                                )
                                candidate = save_candidate("addressed_encoded", prepared)
                            if "duplicate_document" in candidate and "addressed_document" not in candidate:
                                state = operations.data(oid)
                                continue
                            if "skipped" not in candidate:
                                db.ensure_author(
                                    authorship["author_id"], a["name"] if authorship["author_id"] == agent_id else authorship["author_id"], "agent"
                                )
                                with judges.report_neighbors(prepared_peers):
                                    addressed_admission.publish_addressed(
                                        raw_experience, a["class_key"], a["env"], authorship["author_id"], task_id, origin, candidate, save_candidate, journal
                                    )
                            state = operations.data(oid)
                            candidate = state["candidates"][index]
                            for planned_section in candidate.get("section_plans", []):
                                if planned_section["status"] in config.READABLE_ARTIFACT_STATUSES:
                                    aid = planned_section["artifact_id"]
                                    prepared_peers[aid] = (candidate["section_epochs"][aid], planned_section["status"])
                            continue
                        if len(raw_experience) > long_experience.LONG_THRESHOLD:
                            trial = {"body": raw_experience, "env": a["env"], "class_key": a["class_key"]}
                            path = novelty.classify(trial, prepared_peers)
                            if ("new" if path["novelty"] == "new" else "related") != candidate.get("document_admission", {}).get("novelty"):
                                prepared = long_admission.admit(
                                    raw_experience, a["class_key"], a["env"], journal, origin, candidate, save_candidate, direct=path["novelty"] == "new"
                                )
                                candidate = save_candidate("encoded", prepared)
                        elif "spec" not in candidate:
                            from .work_order import WorkOrderConflict

                            try:
                                spec = memory.typify(raw_experience, a["class_key"], a["env"])
                            except WorkOrderConflict as conflict:
                                # Conclusive semantic refusals belong to this candidate. Keep
                                # malformed answers and transport failures on the recovery path.
                                save_candidate("order_rejected", {"skipped": {"reason": "work_order_" + conflict.conflict}})
                                continue
                            candidate = save_candidate("encoded", {"spec": spec})
                        if "artifact_id" not in candidate:
                            spec = candidate["spec"]
                            if structured_fact:
                                from ..core import fact_binding, fact_vocabulary

                                claim = (spec.get("beacon") or {}).get("claim")
                                reason = None
                                if not claim:
                                    reason = "unbound_fact"
                                elif not fact_vocabulary.directed_fact(claim["goal"], claim["relation"]):
                                    reason = "unknown_fact_relation"
                                elif not fact_binding.binds_journal(raw_experience, journal):
                                    reason = "missing_fact_citation"
                                else:
                                    statement, _, span = fact_binding.parts(raw_experience)
                                    if not span or fact_binding.citation_quality(journal, span, statement) == "clipped":
                                        reason = "incomplete_fact_citation"
                                if reason:
                                    save_candidate("fact_unbound", {"skipped": {"reason": reason}})
                                    continue
                            # A new report repeating an existing contribution gets a real comparison,
                            # but never an extra published card or new votes on the original version.
                            proposal = dict(
                                spec,
                                id=f"proposal_{task_id}_{index}",
                                source_task_id=task_id,
                                version=1,
                                panel_epoch=oid,
                                author_id=agent_id,
                                class_key=a["class_key"],
                                env=a["env"],
                                status=config.ST_NEW,
                                retired=False,
                                supersedes=None,
                                origin=origin,
                                beacon_json=json.dumps(spec.get("beacon") or {}, ensure_ascii=False, sort_keys=True),
                            )
                            duplicate = novelty.classify(proposal, prepared_peers)
                            if duplicate["novelty"] == "duplicate":
                                comparisons[index] = (proposal, duplicate)
                                with judges.report_neighbors(prepared_peers):
                                    if not judges.comparison_valid(proposal, candidate.get("comparison", []), journal):
                                        save_candidate("duplicate_review", {"comparison": judges.prepare_comparison(proposal, journal)})
                                state = operations.data(oid)
                                continue
                            with db.atomic():
                                db.ensure_author(
                                    authorship["author_id"], a["name"] if authorship["author_id"] == agent_id else authorship["author_id"], "agent"
                                )
                                spec = candidate["spec"]
                                aid = memory.create_artifact(
                                    spec["kind"],
                                    a["class_key"],
                                    a["env"],
                                    spec["title"],
                                    spec["body"],
                                    spec["preconditions"],
                                    authorship["author_id"],
                                    config.ST_NEW,
                                    pre=spec.get("pre"),
                                    subnet=spec.get("subnet", ""),
                                    **({"beacon": spec["beacon"]} if spec.get("beacon") else {}),
                                    source_task=task_id,
                                    origin=origin,
                                )
                                candidate = save_candidate("artifact_created", {"artifact_id": aid, "candidate_epoch": db.judge_records().state_token(aid)})
                        if "panel" not in candidate:
                            aid = candidate["artifact_id"]
                            draft_row = db.judge_records().artifact(aid)
                            if draft_row is None or draft_row["panel_epoch"] != candidate["candidate_epoch"]:
                                raise ValueError("stale_publication_member")
                            route = planned[aid] = novelty.classify(dict(draft_row), prepared_peers)
                            path_kind = "new" if route["novelty"] == "new" else "related"
                            if candidate.get("document_admission", {}).get("novelty", path_kind) != path_kind:
                                # A concurrent publication changed the route while encoding.
                                replan = True
                                break
                            projected = config.ST_VERIFIED
                            if route["novelty"] != "new":
                                with judges.report_neighbors(prepared_peers):
                                    if "judgments" not in candidate or judges.panel_needs_review(aid, candidate["judgments"], journal):
                                        verdicts = judges.prepare_panel(aid, journal)
                                        candidate = save_candidate("judgments_prepared", {"judgments": verdicts})
                                projected = judges.projected_status(candidate["judgments"])
                            gate = candidate.get("document_admission")
                            if gate and not (gate["all_parts_accepted"] and gate["consistency_accepted"]):
                                projected = config.ST_REJECTED
                            if route["novelty"] != "duplicate" and projected in config.READABLE_ARTIFACT_STATUSES:
                                prepared_peers[aid] = (candidate["candidate_epoch"], projected)
                        state = operations.data(oid)
                    # A final skipped statement also checkpoints its decision, but
                    # exits the loop before the ordinary prepared-card refresh.
                    state = operations.data(oid)
                    if replan:
                        continue
                    try:
                        with db.atomic():
                            repo = db.judge_records()
                            repo.lock_publication()
                            committed_peers: dict[str, tuple[str, str]] = {}
                            staged_statuses: dict[str, str] = {}
                            for position, item in enumerate(state["candidates"]):
                                if "duplicate_document" in item and "addressed_document" not in item:
                                    duplicate_doc = item["duplicate_document"]
                                    route = addressed_admission.document_route(
                                        normalized[position], item["addressed_admission"]["parts"], a["class_key"], a["env"], committed_peers
                                    )
                                    if route != duplicate_doc["route"]:
                                        raise novelty.CorpusChanged
                                    item["skipped"] = novelty.skip_duplicate(f"proposal_{task_id}_{position}", {**route, "version": 1}, duplicate_doc["votes"])
                                    continue
                                if position in comparisons:
                                    proposal, prior_route = comparisons[position]
                                    with judges.report_neighbors(committed_peers):
                                        if novelty.classify(proposal, committed_peers) != prior_route or not judges.comparison_valid(
                                            proposal, item["comparison"], journal
                                        ):
                                            raise novelty.CorpusChanged
                                    item["skipped"] = novelty.skip_duplicate(proposal["id"], prior_route, item["comparison"])
                                    continue
                                if "section_plans" in item and not item.get("addressed_published"):
                                    staged_statuses.update(addressed_admission.commit_sections(item, normalized[position], task_id, committed_peers, journal))
                                    continue
                                if "artifact_id" not in item or "panel" in item:
                                    continue
                                aid = item["artifact_id"]
                                current = repo.lock_panel([aid]).get(aid)
                                if (
                                    not current
                                    or current["status"] != config.ST_NEW
                                    or current["retired"]
                                    or current["source_task_id"] != task_id
                                    or current["panel_epoch"] != item.get("candidate_epoch")
                                    or repo.has_verdict(aid)
                                    or repo.has_judgments(aid)
                                ):
                                    raise ValueError("stale_publication_member")
                                # The whole group is locked and committed together. An earlier
                                # admitted member is a real relation target only inside this transaction.
                                route = novelty.classify(current, committed_peers)
                                if route != planned[aid]:
                                    raise novelty.CorpusChanged
                                if route["novelty"] == "duplicate":
                                    # A concurrent publication caught up with a previously staged draft.
                                    with judges.report_neighbors(committed_peers):
                                        if judges.panel_needs_review(aid, item["judgments"], journal):
                                            raise novelty.CorpusChanged
                                    db.artifact_writes().retire(aid)
                                    item["retired_draft"] = item.pop("artifact_id")
                                    item["skipped"] = novelty.skip_duplicate(aid, route, item["judgments"])
                                    continue
                                if route["novelty"] == "new":
                                    panel = novelty.admit_new(current)
                                else:
                                    with judges.report_neighbors(committed_peers):
                                        if judges.panel_needs_review(aid, item["judgments"], journal):
                                            raise novelty.CorpusChanged
                                        panel = judges.apply_panel(aid, item["judgments"], reward_author=False)
                                    panel.update(novelty="related", panel_called=True, connection=route)
                                document_gate = item.get("document_admission")
                                if document_gate:
                                    if not db.long_experience_records().document(aid):
                                        long_experience.register_document(aid, item["document_sections"], document_gate)
                                    panel["document_coverage"] = {
                                        k: document_gate[k] for k in ("parts", "all_parts_checked", "all_parts_accepted", "consistency_accepted")
                                    }
                                    if not document_gate["all_parts_accepted"] or not document_gate["consistency_accepted"]:
                                        db.artifact_writes().update_status(aid, config.ST_REJECTED)
                                        panel["status"] = config.ST_REJECTED
                                        panel["document_gate_rejected"] = True
                                        db.log("документ.допуск_отклонён", aid, panel["document_coverage"])
                                staged_statuses[aid] = panel["status"]
                                if panel["status"] in config.READABLE_ARTIFACT_STATUSES:
                                    committed_peers[aid] = (item["candidate_epoch"], panel["status"])
                                panel["publication_epoch"] = repo.state_token(aid)
                                item["panel"] = panel
                            aids = [
                                aid
                                for item in state["candidates"]
                                for aid in (item.get("addressed_artifact_ids") or ([item["artifact_id"]] if "artifact_id" in item else []))
                            ]
                            panels = [
                                p
                                for entry in state["candidates"]
                                for p in (entry.get("addressed_panel_results") or ([entry["panel"]] if "panel" in entry else []))
                            ]
                            if sorted(aids) != sorted(p["artifact_id"] for p in panels):
                                raise ValueError("incomplete_publication_set")
                            target_refs = [
                                (r["target_id"], r["target_version"]) for p in panels for vote in p.get("verdicts", []) for r in vote.get("relations", [])
                            ]
                            repo = db.judge_records()
                            rows = repo.lock_panel(sorted(set(aids) | {ref for ref, _ in target_refs}))
                            for ref, version in target_refs:
                                row = rows.get(ref)
                                if (
                                    not row
                                    or row["retired"]
                                    or row["version"] != version
                                    or row["status"] not in (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON, config.ST_MINORITY)
                                ):
                                    raise ValueError("stale_publication_relation")
                            for item in panels:
                                aid = item["artifact_id"]
                                current = rows.get(aid)
                                if (
                                    not current
                                    or current["retired"]
                                    or current["status"] != staged_statuses.get(aid, config.ST_NEW)
                                    or current["panel_epoch"] != item.get("publication_epoch")
                                ):
                                    raise ValueError("stale_publication_member")
                                if aid not in staged_statuses:
                                    repo.set_status(item["status"], aid)
                            publication = judges.apply_publication_group(aids)
                            weights.recompute_for(aids)
                            operations.checkpoint(
                                oid, "publication_settled", {"publication_settled": True, "publication": publication, "candidates": state["candidates"]}
                            )
                    except novelty.CorpusChanged:
                        # Nothing in this group was committed. Reuse typed drafts
                        # and only re-ask judges whose exact evidence changed.
                        state = operations.data(oid)
                        continue
                    state = operations.data(oid)
            out = {
                "task_id": task_id,
                "accepted": True,
                "verification": ver,
                "learning_applied": effective_learn,
                "usage": operations.usage(oid, call.snapshot()),
            }
            if effective_learn and (list_mode or normalized):
                decisions = [
                    panel
                    for item in state.get("candidates", [])
                    for panel in (item.get("addressed_panel_results") or ([item["panel"]] if "panel" in item else []))
                ]
                out["admissions"] = [p for p in decisions if p.get("novelty") == "new"]
                out["skipped_experiences"] = [{"index": n, **item["skipped"]} for n, item in enumerate(state.get("candidates", [])) if "skipped" in item]
            if list_mode:
                out.update(
                    artifacts=[
                        long_experience.report_view(memory.artifact_view(aid))
                        for item in state.get("candidates", [])
                        for aid in (item.get("addressed_artifact_ids") or ([item["artifact_id"]] if "artifact_id" in item else []))
                    ],
                    panels=[p for p in decisions if p.get("novelty") != "new"] if effective_learn else [],
                )
                out.setdefault("skipped_experiences", [])
                if normalized and not effective_learn:
                    out["опыт_не_сохранён"] = "Learning is frozen for this phase."
            elif effective_learn and normalized:
                entry = state["candidates"][0]
                if "artifact_id" in entry:
                    out["artifact"] = memory.artifact_view(entry["artifact_id"])
                    if entry["panel"].get("novelty") != "new":
                        out["panel"] = entry["panel"]
            elif new_experience.strip() and not effective_learn:
                out["опыт_не_сохранён"] = "Learning is frozen for this phase."
            with db.atomic():
                store.close(task_id)
                out = operations.complete(oid, out)
        return _j(out)
    except Exception as exc:
        # Replaying the same payload resumes only uncommitted stages.
        if "call" in locals():
            operations.checkpoint(oid, "interrupted", {"usage": operations.usage(oid, call.snapshot())})
        return _j(operations.fail(oid, "failed", getattr(exc, "error_type", type(exc).__name__), error_detail(exc)))


def era_close_borrow(
    borrow_id: str,
    agent_id: str,
    outcome: str,
    applied_ids: str = "",
    mismatch: str = "",
    exec_steps: int = 0,
    exec_tokens: int = 0,
    exec_cost: float = 0.0,
    learn: bool = True,
    protocol: str = "",
    application_reports: list[dict] | None = None,
) -> str:
    """Close a borrow with the supplied outcome. The caller's agent identity must match the owner."""
    ids = [x.strip() for x in applied_ids.split(",") if x.strip()]
    from ..models import llm

    effective_learn = llm.strict_bool(learn, "learn") and not operations.held_out()

    try:
        res = borrows.close_borrow(
            borrow_id,
            outcome,
            ids,
            mismatch,
            exec_steps=exec_steps,
            exec_tokens=exec_tokens,
            exec_cost=exec_cost,
            agent_id=agent_id,
            learn=effective_learn,
            protocol=protocol or None,
            application_reports=application_reports,
        )
    except PermissionError as e:
        return _j({"error": str(e)})
    if effective_learn:
        weights.recompute_for(res.get("applied", []))  # The maintenance tick performs the full PageRank recomputation.
    return _j(res)
