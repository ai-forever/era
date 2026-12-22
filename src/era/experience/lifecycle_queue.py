"""Queue of lifecycle observations: source changes, declared deviations and their review input."""

from __future__ import annotations
from ..storage.pg import Row

import json


def _enqueue(kind: str, target_id: str, payload: dict) -> str:
    from ..storage import database as db
    from . import practice, operations

    if operations.held_out():
        raise ValueError("frozen profile cannot enqueue lifecycle work")
    raw = practice.canonical(payload)
    digest = practice.digest(payload)
    rid = "lcr_" + practice.digest([kind, target_id, digest])[:32]
    db.lifecycle_records().enqueue(rid, kind, target_id, raw, digest, "pending", db.now())
    return rid


def enqueue_source(review_id: str, *, replacement_id: str | None = None) -> str:
    """Queue a derived-artifact review bound to the recorded revision of its source."""
    from ..storage import database as db
    from . import memory, provenance

    row = db.lifecycle_records().derivation_review(review_id)
    if not row:
        raise ValueError("durable derivation review required")
    source = memory.artifact_view(row["source_id"])
    return _enqueue(
        "source_change",
        row["derived_id"],
        {"review_id": review_id, "replacement_id": replacement_id, "source_revision": provenance.source_revision(source) if source else None},
    )


def record_application(report_id: str, borrow_id: str, delivered: dict, report: dict, *, learn: bool) -> str | None:
    """Persist the application trajectory and queue a mismatch review when eligible for learning."""
    from ..storage import database as db
    from . import practice, trajectory, operations

    trace = trajectory.compare(delivered, report)
    trace["planned_execution"] = trajectory.report_step(borrow_id, report_id, report)
    raw, sha = practice.canonical(trace), practice.digest(trace)
    row = db.lifecycle_records().trajectory_hash(report_id)
    if row and row["payload_sha256"] != sha:
        raise ValueError("trajectory receipt replay conflict")
    db.lifecycle_records().add_trajectory(report_id, borrow_id, delivered["id"], raw, sha, db.now())
    if learn and not operations.held_out() and report["applied"] and (trace["differences"] or report["cause"] != "none"):
        return _enqueue("application_mismatch", delivered["id"], {"report_id": report_id, "borrow_id": borrow_id, "trajectory_sha256": sha})
    return None


def _verification_conflict_evidence(report_id: str) -> tuple[dict, dict, dict]:
    from ..storage import database as db
    from . import practice, policy

    store = db.lifecycle_records()
    report = store.application_report(report_id)
    verification = store.verification(report_id)
    if (
        not report
        or not verification
        or report["protocol"] != practice.PROTOCOL
        or report["result"] != "success"
        or report["verification"] != "rejected"
        or not report["learning_allowed"]
        or verification["verdict"] != "rejected"
        or verification["policy_version"] != policy.VERSION
    ):
        raise ValueError("exact rejected success verification required")
    claim, assessment = json.loads(report["report_json"]), json.loads(verification["receipt_json"])
    if (
        practice.digest(claim) != report["report_sha256"]
        or assessment.get("artifact_id") != report["artifact_id"]
        or assessment.get("verdict") != "rejected"
        or assessment.get("verified") is not False
    ):
        raise ValueError("verification conflict evidence integrity failure")
    payload = {
        "report_ref": {"id": report_id, "sha256": report["report_sha256"]},
        "verification_ref": {
            "report_id": report_id,
            "policy_version": verification["policy_version"],
            "evidence_sha256": verification["evidence_sha256"],
            "receipt_sha256": practice.digest(assessment),
            "verifier": verification["verifier"],
        },
        "borrow_id": report["borrow_id"],
        "artifact_version": report["artifact_version"],
        "content_sha256": report["content_sha256"],
        "reason": "independent_verifier_rejected_success_claim",
    }
    return dict(report), dict(verification), payload


def record_verification_conflict(report_id: str, *, learn: bool) -> str | None:
    """Queue conflicting evidence, never convert a rejected claim into a failure."""
    from ..storage import database as db
    from . import operations

    if not learn or operations.held_out():
        return None
    row = db.lifecycle_records().report_permission(report_id)
    if row and not row["learning_allowed"]:
        return None
    report, _, payload = _verification_conflict_evidence(report_id)
    return _enqueue("application_verification_conflict", report["artifact_id"], payload)


def _practice_evidence(artifact_ids: list[str]) -> dict[str, dict]:
    """Already admitted exact-version local reports, never global task scores."""
    from ..storage import database as db
    from . import memory, practice

    evidence = {}
    for aid in sorted(set(artifact_ids)):
        art = memory.artifact_view(aid)
        if not art:
            continue
        for row in db.lifecycle_records().practice_evidence(aid, art["version"], practice.content_hash(art)):
            record = dict(row)
            if practice.digest(json.loads(record["report_json"])) != record["report_sha256"]:
                raise ValueError("new lifecycle evidence integrity failure")
            evidence[record["id"]] = record
    return evidence


def _relevant_artifacts(row: Row | dict, payload: dict) -> list[str]:
    from ..storage import database as db

    ids = [row["target_id"]]
    if row["kind"] == "source_change":
        review = db.lifecycle_records().derivation_source(payload["review_id"])
        if review:
            ids.append(review["source_id"])
        if payload.get("replacement_id"):
            ids.append(payload["replacement_id"])
    return ids


def discover_new_evidence(*, max_items: int = 20) -> list[str]:
    """Create new logical reviews when a waiting decision has new local proof.

    The old paid decision stays immutable. UNKNOWN is never eligible, and merely
    changing a stage ID or repeating the same report cannot create new work.
    """
    from ..storage import database as db
    from . import memory, practice, provenance

    store = db.lifecycle_records()
    created: list[str] = []
    for row in store.awaiting_evidence():
        if len(created) >= max_items:
            break
        payload, result = json.loads(row["payload_json"]), json.loads(row["result_json"])
        baseline = result.get("evidence_revisions")
        # Older/incomplete decisions have no reliable cutoff. Do not reinterpret
        # preexisting reports as newly obtained evidence.
        if not isinstance(baseline, dict):
            continue
        relevant = _practice_evidence(_relevant_artifacts(row, payload))
        fresh = {rid: practice.digest(record) for rid, record in relevant.items() if practice.digest(record) != baseline.get(rid)}
        if not fresh:
            continue
        if row["kind"] == "source_change":
            review = store.derivation_review(payload["review_id"])
            source = memory.artifact_view(review["source_id"]) if review else None
            if not review or review["state"] != "needs_review" or payload.get("source_revision") != (provenance.source_revision(source) if source else None):
                continue
        successor = _enqueue(row["kind"], row["target_id"], {**payload, "continued_from": row["id"], "new_evidence": fresh})
        store.continue_review(row["id"])
        created.append(successor)
    return created


def _input(row: Row | dict) -> dict:
    from ..storage import database as db
    from . import memory, practice, provenance

    store = db.lifecycle_records()
    payload = json.loads(row["payload_json"])
    if practice.digest(payload) != row["payload_sha256"]:
        raise ValueError("lifecycle payload integrity failure")
    target = memory.artifact_view(row["target_id"])
    if not target:
        raise ValueError("lifecycle target unavailable")
    value = {
        "kind": row["kind"],
        "target": target,
        "target_revision": provenance.source_revision(target),
        "payload": payload,
        "practice_policy": "binary-addressed-v1-unchanged",
        "native_executions": 0,
    }
    if row["kind"] == "source_change":
        review = store.derivation_review(payload["review_id"])
        if not review:
            raise ValueError("derivation review missing")
        source = memory.artifact_view(review["source_id"])
        snapshot = store.source_snapshot(target["id"], review["source_id"])
        linkage = store.lineage_entry(target["id"], review["source_id"])
        replacement = memory.artifact_view(payload.get("replacement_id")) if payload.get("replacement_id") else None
        original = json.loads(snapshot[0]) if snapshot else None
        comparison = replacement or source
        diff = provenance.source_diff(original, comparison, json.loads(linkage["obligations_json"])) if original and comparison and linkage else None
        value.update(
            review=dict(review),
            source=source,
            original=original,
            replacement=replacement,
            source_revision=provenance.source_revision(source) if source else None,
            replacement_revision=provenance.source_revision(replacement) if replacement else None,
            diff=diff,
            lineage=[dict(r) for r in store.lineage(target["id"])],
        )
    elif row["kind"] == "application_mismatch":
        from . import trajectory

        report = store.application_report(payload["report_id"])
        trace = store.trajectory_record(payload["report_id"])
        if not report or not trace or trace["payload_sha256"] != payload["trajectory_sha256"]:
            raise ValueError("addressed mismatch evidence missing")
        data = json.loads(trace["payload_json"])
        if practice.digest(data) != trace["payload_sha256"]:
            raise ValueError("trajectory integrity failure")
        value.update(
            report=dict(report),
            trajectory=data,
            declared_plans=[
                {"plan": json.loads(p["plan_json"]), "evaluation": trajectory.evaluate(p["id"])} for p in store.plans_for_borrow(payload["borrow_id"])
            ],
            attribution_note="Consumer claims are not independent proof; negative contract admission is not re-verified or reweighted here.",
        )
    elif row["kind"] == "application_verification_conflict":
        conflict_report, verification, expected = _verification_conflict_evidence(payload["report_ref"]["id"])
        if conflict_report["artifact_id"] != row["target_id"] or any(payload.get(key) != value for key, value in expected.items()):
            raise ValueError("verification conflict references changed")
        value.update(
            report=conflict_report,
            verification=verification,
            attribution_note="Independent verification rejected a positive consumer claim. This conflict is not proof of artifact failure and grants no practice credit or penalty.",
        )
    else:
        raise ValueError("unsupported lifecycle review kind")
    relevant = _practice_evidence(_relevant_artifacts(row, payload))
    value["evidence_revisions"] = {rid: practice.digest(record) for rid, record in relevant.items()}
    value["evidence_reports"] = []
    for rid, sha in payload.get("new_evidence", {}).items():
        if rid not in relevant or practice.digest(relevant[rid]) != sha:
            raise ValueError("new lifecycle evidence revision changed")
        value["evidence_reports"].append(relevant[rid])
    if payload.get("continued_from"):
        prior = store.review(payload["continued_from"])
        if not prior or prior["target_id"] != row["target_id"] or prior["kind"] != row["kind"] or not value["evidence_reports"]:
            raise ValueError("new lifecycle review lacks bound prior decision and new evidence")
        value["prior_decision"] = json.loads(prior["result_json"])
    value["evidence_sources"] = {
        name: practice.canonical(value[name])
        for name in (
            "target",
            "source",
            "original",
            "replacement",
            "report",
            "trajectory",
            "diff",
            "declared_plans",
            "verification",
            "evidence_reports",
            "prior_decision",
        )
        if value.get(name) is not None
    }
    return value


def discover_source_changes() -> list[str]:
    """Reconcile exact source revisions before dispatch; never call a model."""
    from ..storage import database as db
    from . import memory, practice, provenance

    store, discovered = db.lifecycle_records(), []
    for line in store.derivations():
        source = memory.artifact_view(line["source_id"])
        invalid = (
            not source
            or source["version"] != line["source_version"]
            or practice.content_hash(source) != line["source_sha256"]
            or source["retired"]
            or provenance.withdrawn_or_expired(source, db.now())
        )
        if not invalid:
            continue
        revision = provenance.source_revision(source) if source else None
        prior = store.previous_source_changes(line["derived_id"])

        # Any durable attempt (including UNKNOWN) owns this revision forever.
        # A genuinely later source revision generates a different queued event.
        def same_revision(previous: Row) -> bool:
            data = json.loads(previous["payload_json"])
            review = store.derivation_source(data["review_id"])
            return data.get("source_revision") == revision and review is not None and review[0] == line["source_id"]

        if any(same_revision(r) for r in prior):
            continue
        discovered.extend(provenance.notify_source_change(line["source_id"], reason="exact_source_revision_changed"))
    return sorted(set(discovered))


def _unchanged_semantics(current: dict) -> dict | None:
    from ..storage import database as db
    from . import practice, provenance

    source = current.get("source")
    diff = current.get("diff")
    if (
        current["kind"] != "source_change"
        or current.get("replacement") is not None
        or not diff
        or not diff["semantic_projection_equal"]
        or not source
        or source["retired"]
        or current["review"]["reason"] != "exact_source_revision_changed"
        or provenance.withdrawn_or_expired(source, db.now())
    ):
        return None
    return {
        "decision": "keep",
        "reason": "Exact comparison preserved body, address, contracts and validity; only nonsemantic metadata changed.",
        "evidence": [{"ref": "diff", "excerpt": practice.canonical(diff)}],
        "restricted_scope": [],
        "proposal": None,
    }


def artifact_restrictions(artifact_id: str, state: dict | None = None) -> list[dict[str, str]]:
    """Return review IDs and reasons whose artifact revision and scope match the current state."""
    from ..storage import database as db
    from . import memory, provenance

    artifact = memory.artifact_view(artifact_id)
    if not artifact:
        return []
    revision = provenance.source_revision(artifact)
    return [
        {"review_id": r["review_id"], "reason": r["reason"]}
        for r in db.lifecycle_records().restrictions(artifact_id)
        if r["artifact_revision"] == revision and provenance._scope_applies(json.loads(r["scope_json"]), state)
    ]
