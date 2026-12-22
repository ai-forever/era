"""Bounded learning-only review of source changes and declared deviations.

The queue stores observations, not truth labels. An FA proposes a decision;
new artifact versions additionally pass the ordinary independent panel. No
practice credit, native episode, canon mutation, or paid replay is implied.
"""

from __future__ import annotations
from ..storage.pg import Row

import json


# Imported names are re-exported: they are this module's public surface.
from .lifecycle_queue import (
    _input,
    _unchanged_semantics,
    artifact_restrictions as artifact_restrictions,
    discover_new_evidence,
    discover_source_changes,
    enqueue_source as enqueue_source,
    record_application as record_application,
    record_verification_conflict as record_verification_conflict,
)
from .lifecycle_review import REVIEW_SYSTEM, _validate_decision, _validate_or_correct_evidence
from ..foundation.failure_codes import error_detail
from ..foundation.runtime_io import is_sha256


DEFAULT_POLICY = {"schema": "lifecycle-stage-v1", "max_items": 20, "max_calls": 80, "max_tokens": 250000, "timeout_s": 900, "max_input_chars": 160000}


def _policy(policy: dict | None) -> dict:
    result = dict(DEFAULT_POLICY if policy is None else policy)
    if set(result) != set(DEFAULT_POLICY) or result["schema"] != DEFAULT_POLICY["schema"]:
        raise ValueError("lifecycle policy schema mismatch")
    for key in ("max_items", "max_calls", "max_tokens", "timeout_s", "max_input_chars"):
        if type(result[key]) is not int or result[key] <= 0:
            raise ValueError("positive lifecycle cap required")
    if result["max_items"] > 100 or result["max_input_chars"] > 1000000:
        raise ValueError("lifecycle bounds exceeded")
    return result


def _candidate(current: dict, decision: dict, oid: str) -> tuple[str, list[dict]]:
    from ..storage import database as db
    from . import memory, operations, judges, practice
    from ..foundation import config

    target, proposal = current["target"], decision["proposal"]
    with db.atomic():
        db.ensure_author("era-lifecycle", "Era lifecycle reviewer", "agent")
        aid = memory.create_artifact(
            target["kind"],
            target["class_key"],
            target["env"],
            proposal["title"],
            proposal["body"],
            proposal["preconditions"],
            "era-lifecycle",
            config.ST_NEW,
            supersedes=target["id"],
            beacon=proposal["beacon"],
            origin="lifecycle-review",
        )
        operations.checkpoint(oid, "candidate", {"candidate_id": aid})
    panel = judges.prepare_panel(
        aid,
        journal=practice.canonical(
            {"review": current, "decision": decision, "mandatory": "Preserve every required step, condition, exception and dependency. No inherited practice."}
        ),
        fail_closed=True,
    )
    return aid, panel


def _publish(row: Row | dict, current: dict, decision: dict, candidate: str | None, panel: list[dict] | None, oid: str) -> dict:
    from ..storage import database as db
    from . import practice, provenance, judges
    from ..foundation import config

    store = db.lifecycle_records()
    if practice.digest(_input(row)) != practice.digest(current):
        raise ValueError("lifecycle input changed after review")
    result = dict(
        decision,
        candidate_id=candidate,
        native_executions=0,
        practice_changed=False,
        source_credit_inherited=False,
        evidence_revisions=current["evidence_revisions"],
    )
    if candidate:
        if panel is None:
            raise ValueError("lifecycle_panel_missing")
        verdict = judges.apply_panel(candidate, panel, reward_author=False)
        result["panel"] = verdict
        if verdict["status"] != config.ST_VERIFIED:
            result["decision"] = "request_observation"
            result["reason"] = "Successor panel did not admit the proposed change."
    action = result["decision"]
    if row["kind"] == "source_change" and action != "request_observation":
        provenance.resolve(
            current["review"]["id"],
            decision=action,
            reason=result["reason"],
            evidence=result["evidence"],
            restricted_scope=result["restricted_scope"],
            candidate_id=candidate,
            expected_revision=current["source_revision"],
        )
        if candidate and action == "new_version":
            # The successor is independent and not automatically canonized.
            # Preserve exact provenance, replacing only the explicitly reviewed source.
            sources, obligations, replacements = [], [], {}
            for line in current["lineage"]:
                old = line["source_id"]
                new = (current.get("replacement") or current.get("source")) if old == current["review"]["source_id"] else None
                if new is None:
                    from . import memory

                    new = memory.artifact_view(old)
                if not new or new["retired"] or new["status"] in provenance.WITHDRAWN_STATUSES:
                    raise ValueError("successor requires currently admissible provenance")
                sources.append(new)
                replacements[old] = new["id"]
                for entry in json.loads(line["obligations_json"]):
                    if entry not in obligations:
                        obligations.append(entry)
            obligations = [dict(entry, sources=[replacements[x] for x in entry["sources"]]) for entry in obligations]
            provenance.attach(candidate, sources, obligations=obligations)
    elif row["kind"] in ("application_mismatch", "application_verification_conflict") and action in ("restrict", "withdraw", "new_version"):
        store.save_restriction(
            row["id"], row["target_id"], practice.canonical(result["restricted_scope"]), current["target_revision"], result["reason"], db.now()
        )
    state = "awaiting_evidence" if action == "request_observation" else "resolved"
    store.finish(state, practice.canonical(result), oid, row["id"])
    return {"review_id": row["id"], "state": state, **result}


def pending_reviews() -> list[dict]:
    """Read existing pending observations; never discover, claim, or dispatch."""
    from ..storage import database as db
    from . import practice

    return [
        {
            "review_id": row["id"],
            "kind": row["kind"],
            "target_id": row["target_id"],
            "state": row["state"],
            "payload_sha256": row["payload_sha256"],
            "input_sha256": practice.digest(_input(row)),
        }
        for row in db.lifecycle_records().pending_reviews()
    ]


def validate_selection(selected_reviews: list[dict], *, max_items: int) -> list[dict]:
    """Validate the owner's exact queue selection, without changing core state."""
    if not isinstance(selected_reviews, list) or not selected_reviews or len(selected_reviews) > max_items:
        raise ValueError("explicit_bounded_lifecycle_selection_required")
    result, seen = [], set()
    for item in selected_reviews:
        if (
            not isinstance(item, dict)
            or set(item) != {"review_id", "payload_sha256", "input_sha256"}
            or not isinstance(item["review_id"], str)
            or not item["review_id"]
            or len(item["review_id"]) > 200
            or item["review_id"] in seen
            or any(not is_sha256(item[k]) for k in ("payload_sha256", "input_sha256"))
        ):
            raise ValueError("exact_unique_lifecycle_selection_required")
        seen.add(item["review_id"])
        result.append(dict(item))
    return result


def _selected_rows(selection: list[dict]) -> list[dict]:
    from ..storage import database as db
    from . import practice

    rows = []
    for item in selection:
        row = db.lifecycle_records().review(item["review_id"])
        if row is None or row["state"] != "pending" or row["payload_sha256"] != item["payload_sha256"] or practice.digest(_input(row)) != item["input_sha256"]:
            raise ValueError("selected_lifecycle_review_changed_or_unavailable")
        rows.append(dict(row))
    return rows


def run_stage(stage_id: str, policy: dict | None = None, *, selected_reviews: list[dict] | None = None) -> dict:
    """Run a bounded lifecycle review stage and expose its durable outcome for exact replay."""
    from ..storage import database as db
    from ..foundation import config
    from ..models import llm
    from . import operations, practice, mutation_ops
    from ..foundation.llm_errors import LLMAdmissionError

    policy = _policy(policy)
    if operations.held_out() or not isinstance(stage_id, str) or not stage_id or len(stage_id) > 200:
        raise ValueError("learning-only identified lifecycle stage required")
    payload = {"stage_id": stage_id, "policy": policy}
    selection = None
    if selected_reviews is not None:
        selection = validate_selection(selected_reviews, max_items=policy["max_items"])
        payload["selected_reviews"] = selection
    oid, admitted, replay = operations.begin("lifecycle_stage", "lifecycle_stage:" + stage_id, payload)
    if not admitted:
        if replay is None:
            raise RuntimeError("lifecycle_replay_missing")
        return replay
    done: list[dict] = []
    deferred: list[dict] = []
    try:
        selected_rows = None
        # A different stage ID alone never turns UNKNOWN into a fresh call.
        if db.lifecycle_records().unresolved_review():
            raise ValueError("unresolved prior lifecycle work blocks dispatch")
        if selection is not None:
            selected_rows = _selected_rows(selection)
        else:
            with db.atomic():
                discover_source_changes()
                discover_new_evidence(max_items=policy["max_items"])
        with llm.call_scope(
            operation_id=oid, execution_id=oid, phase="mutation", max_calls=policy["max_calls"], max_tokens=policy["max_tokens"], timeout_s=policy["timeout_s"]
        ) as scope:
            if selected_rows is not None:
                rows = selected_rows
            else:
                try:
                    rows = db.lifecycle_records().scan_pending(max(64, policy["max_items"] * 4))
                except Exception as exc:
                    if getattr(exc, "sqlstate", None) == "25P01":
                        # Queue reads precede both review claims and model calls.
                        return operations.fail(oid, "failed", type(exc).__name__, error_detail(exc))
                    raise
            operations.checkpoint(
                oid, "snapshot", {"input_ids": [r["id"] for r in rows], "model": config.role_models().foundation, "panel_models": config.role_models().judges}
            )
            for index, row in enumerate(rows):
                if len(done) >= policy["max_items"]:
                    deferred.append({"review_id": row["id"], "reason": "item_budget"})
                    continue
                if selected_rows is None:
                    with db.atomic():
                        db.lifecycle_records().save_scan_cursor(json.dumps([row["created_at"], row["id"]]))
                if row["kind"] == "source_change" and not db.lifecycle_records().has_derivation(json.loads(row["payload_json"])["review_id"]):
                    with db.atomic():
                        db.lifecycle_records().mark_stale(practice.canonical({"reason": "source_review_rolled_back"}), row["id"])
                    deferred.append({"review_id": row["id"], "reason": "source_review_rolled_back"})
                    continue
                try:
                    current = _input(row)
                except (ValueError, KeyError) as error:
                    deferred.append({"review_id": row["id"], "reason": "invalid_local_evidence", "error": type(error).__name__})
                    continue
                if selection is not None and practice.digest(current) != selection[index]["input_sha256"]:
                    deferred.append({"review_id": row["id"], "reason": "selected_lifecycle_input_changed_before_dispatch"})
                    continue
                if row["kind"] == "source_change" and (
                    current["review"]["state"] != "needs_review" or current["payload"]["source_revision"] != current["source_revision"]
                ):
                    with db.atomic():
                        db.lifecycle_records().mark_stale(practice.canonical({"reason": "source_event_superseded_or_rolled_back"}), row["id"])
                    deferred.append({"review_id": row["id"], "reason": "superseded_source_event"})
                    continue
                if len(practice.canonical(current)) > policy["max_input_chars"]:
                    deferred.append({"review_id": row["id"], "reason": "evidence_budget"})
                    continue
                with db.atomic():
                    if selection is not None:
                        # Re-read under the write lock immediately before the
                        # durable intent. Earlier queue inspection is no lease.
                        exact = db.lifecycle_records().review(row["id"])
                        expected = selection[index]
                        if exact is None or exact["state"] != "pending" or exact["payload_sha256"] != expected["payload_sha256"]:
                            deferred.append({"review_id": row["id"], "reason": "selected_lifecycle_review_changed_before_dispatch"})
                            continue
                        current = _input(exact)
                        if practice.digest(current) != expected["input_sha256"]:
                            deferred.append({"review_id": row["id"], "reason": "selected_lifecycle_input_changed_before_dispatch"})
                            continue
                        row = dict(exact)
                    if not db.lifecycle_records().claim_review(oid, row["id"]):
                        if selection is not None:
                            deferred.append({"review_id": row["id"], "reason": "selected_lifecycle_review_changed_before_dispatch"})
                            continue
                        deferred.append({"review_id": row["id"], "reason": "concurrent_review"})
                        continue
                    operations.checkpoint(
                        oid,
                        "dispatch_intent",
                        {
                            "current_review": row["id"],
                            "input_sha256": practice.digest(current),
                            "candidate_id": None,
                            "decision": None,
                            "review_call_start": len(scope.budget.attempts),
                            "evidence_revisions": current["evidence_revisions"],
                        },
                    )
                proposal = _unchanged_semantics(current)
                if proposal is None:
                    proposal = llm.ask_role_json("reviser", "strong", REVIEW_SYSTEM, practice.canonical(current), model=config.role_models().foundation)
                    decision = _validate_or_correct_evidence(proposal, current, oid, row["id"])
                else:
                    decision = _validate_decision(proposal, current)
                operations.checkpoint(oid, "decision", {"decision": decision})
                candidate, panel = (None, None)
                if decision["decision"] == "new_version":
                    candidate, panel = _candidate(current, decision, oid)
                with db.atomic():
                    result = _publish(row, current, decision, candidate, panel, oid)
                    done.append(result)
                    operations.checkpoint(oid, "published", {"current_review": None, "candidate_id": None, "completed": done})
            return operations.complete(
                oid,
                {
                    "stage_id": stage_id,
                    "status": "no_eligible_candidates" if not rows else ("completed_with_deferred" if deferred else "completed"),
                    "evaluation_complete": True,
                    "reviewed": done,
                    "deferred": deferred,
                    "policy": policy,
                    "usage": mutation_ops.known_usage(oid, scope),
                    "native_executions": 0,
                    "practice_changed": False,
                },
            )
    except LLMAdmissionError as exc:
        try:
            usage = mutation_ops.known_usage(oid)
        except Exception as error:
            return operations.fail(oid, "unknown", getattr(error, "error_type", type(error).__name__), error_detail(error))
        saved = operations.data(oid)
        with db.atomic():
            mutation_ops.quarantine_artifact(saved.get("candidate_id"))
            if saved.get("current_review"):
                sent = len(scope.budget.attempts) > saved.get("review_call_start", 0)
                state = "awaiting_evidence" if sent or saved.get("decision") is not None else "pending"
                db.lifecycle_records().set_review_state(
                    state,
                    practice.canonical(
                        {
                            "reason": exc.error_type,
                            "decision": "budget_deferred",
                            "paid_decision_preserved": saved.get("decision"),
                            "evidence_revisions": saved.get("evidence_revisions", {}),
                        }
                    ),
                    saved["current_review"],
                )
            return operations.complete(
                oid,
                {
                    "stage_id": stage_id,
                    "status": "completed_with_deferred",
                    "evaluation_complete": True,
                    "reviewed": done,
                    "deferred": deferred + [{"review_id": saved.get("current_review"), "reason": exc.error_type}],
                    "usage": usage,
                    "policy": policy,
                    "native_executions": 0,
                    "practice_changed": False,
                },
            )
    except Exception as exc:
        saved = operations.data(oid)
        with db.atomic():
            if saved.get("current_review"):
                db.lifecycle_records().mark_unknown(saved["current_review"])
        return operations.fail(oid, "unknown", getattr(exc, "error_type", type(exc).__name__), error_detail(exc))


def snapshot() -> dict[str, list[dict]]:
    """Read the lifecycle restrictions included in a memory snapshot."""
    from ..storage import database as db

    return db.lifecycle_records().snapshot_restrictions()


def restore(payload: dict[str, list[dict]]) -> None:
    """Replace the stored lifecycle restrictions from a validated snapshot payload."""
    from ..storage import database as db

    with db.atomic():
        db.lifecycle_records().restore_snapshot(payload)
