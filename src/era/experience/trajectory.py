"""Declared expected conditions compared with addressed observations.

This is a contract monitor, not a prediction of arbitrary environment behavior.
The expectation is taken from the immutable delivery, never inferred after seeing
the outcome. Diagnostics do not change the established binary practice policy.
"""

from __future__ import annotations

import json
from ..storage.pg import Row


def _dependencies(artifact: dict) -> list[dict]:
    """Accepted execution edges include immutable long-source part bindings."""
    deps = list((artifact.get("beacon") or {}).get("dependencies", []))
    for dependency in (artifact.get("source_section") or {}).get("dependencies", []):
        if dependency not in deps:
            deps.append(dependency)
    return deps


def _ordered_steps(artifacts: list[dict]) -> list[dict]:
    """Only accepted dependency edges impose order; retrieval rank never does."""
    by_id = {a["id"]: a for a in artifacts}
    pending, steps = dict(by_id), []
    while pending:
        ready = [a for a in pending.values() if not any(d["artifact_id"] in pending for d in _dependencies(a))]
        if not ready:
            raise ValueError("trajectory dependency cycle")
        for artifact in sorted(ready, key=lambda a: a["id"]):
            expected = expectation(artifact)
            deps = expected["dependencies"]
            steps.append(
                {
                    "step_id": artifact["id"] + ":v" + str(artifact["version"]),
                    "goal": expected["address"],
                    "artifact_id": artifact["id"],
                    "version": artifact["version"],
                    "content_sha256": expected["content_sha256"],
                    "source_section": expected.get("source_section"),
                    "guard": expected["pre"],
                    "expected_observation": expected["post"],
                    "must_follow": [d["artifact_id"] + ":v" + str(d["version"]) for d in deps if d["artifact_id"] in by_id and "satisfied_by" not in d],
                    "external_guards": [d["satisfied_by"] for d in deps if "satisfied_by" in d and d["artifact_id"] not in by_id],
                    "alternative_guards": [
                        {"condition": d["satisfied_by"], "step_id": d["artifact_id"] + ":v" + str(d["version"])}
                        for d in deps
                        if "satisfied_by" in d and d["artifact_id"] in by_id
                    ],
                    "unavailable_dependencies": [d for d in deps if d["artifact_id"] not in by_id and "satisfied_by" not in d],
                }
            )
            pending.pop(artifact["id"])
    return steps


def open_plan(borrow_id: str, delivery: dict, expires_at: float, revision_id: str | None = None) -> dict:
    """Register expected transitions from an already committed delivery."""
    from ..storage import database as db

    with db.atomic():
        return _open_plan(borrow_id, delivery, expires_at, revision_id)


def _open_plan(borrow_id: str, delivery: dict, expires_at: float, revision_id: str | None) -> dict:
    """Pin or replay an exact delivery plan while its borrow is still open."""
    from ..storage import database as db
    from . import practice, borrows

    store = db.trajectory_records()
    borrow = store.borrow(borrow_id)
    if not borrow or borrow["closed_at"] is not None:
        raise ValueError("open exact borrow required for trajectory plan")
    if type(expires_at) not in (int, float) or not db.now() < expires_at <= borrow["expires_at"]:
        raise ValueError("trajectory must expire within its borrow")
    # The receipt is validated by the borrower implementation; pin its exact
    # payload and forbid hand-picked/reconstructed subsets.
    history = borrows.delivery_history(borrow_id)
    payloads = [borrows.delivery_receipt(borrow_id)["payload"]] + [x["payload"] if "payload" in x else x for x in history]
    if not any(practice.digest(p) == practice.digest(delivery) for p in payloads):
        raise ValueError("trajectory plan requires exact durable delivery revision")
    revision = revision_id or practice.digest(delivery)
    plan: dict = {
        "schema": "declared-trajectory-plan-v1",
        "borrow_id": borrow_id,
        "revision_id": revision,
        "delivery_sha256": practice.digest(delivery),
        "ordering": "accepted_dependencies_only",
        "steps": _ordered_steps(delivery["artifacts"]),
        "prediction_scope": "declared_conditions_not_arbitrary_environment",
        "expires_at": expires_at,
    }
    digest = practice.digest(plan)
    pid = "trp_" + practice.digest([borrow_id, revision])[:32]
    previous = store.plan(pid)
    if previous:
        if previous["plan_sha256"] != digest:
            raise ValueError("immutable trajectory plan replay conflict")
        return {"plan_id": pid, "plan_sha256": digest, "replayed": True}
    if store.has_reports(borrow_id):
        raise ValueError("trajectory expectation cannot be authored after application report")
    store.save_plan(pid, borrow_id, revision, practice.canonical(plan), digest, db.now(), expires_at)
    return {"plan_id": pid, "plan_sha256": digest, "steps": len(plan["steps"]), "replayed": False}


def _plan(row: Row) -> dict:
    from . import practice

    plan = json.loads(row["plan_json"])
    if practice.digest(plan) != row["plan_sha256"]:
        raise ValueError("trajectory plan integrity failure")
    return plan


def delivery_plan(borrow_id: str) -> dict:
    """Check that the pinned plan belongs to the active delivery revision."""
    from ..storage import database as db
    from . import borrows, practice

    history = borrows.delivery_history(borrow_id)
    current = history[-1]["payload"] if history else borrows.delivery_receipt(borrow_id)["payload"]
    revision = history[-1]["sha256"] if history else practice.digest(current)
    pid = "trp_" + practice.digest([borrow_id, revision])[:32]
    row = db.trajectory_records().plan(pid)
    if not row or row["expires_at"] <= db.now():
        raise ValueError("execution_plan_unavailable")
    plan = _plan(row)
    if (
        plan["borrow_id"] != borrow_id
        or plan["delivery_sha256"] != practice.digest(current)
        or plan["revision_id"] != revision
        or plan["steps"] != _ordered_steps(current["artifacts"])
    ):
        raise ValueError("execution_plan_invalid")
    return {
        "plan_id": pid,
        "plan_sha256": row["plan_sha256"],
        "steps": [
            {field: step[field] for field in ("step_id", "artifact_id", "version", "must_follow", "external_guards", "alternative_guards")}
            for step in plan["steps"]
        ],
    }


def _observe(row: Row | dict, event_id: str, payload: dict, at: float) -> str:
    from ..storage import database as db
    from . import practice

    digest = practice.digest(payload)
    oid = "tro_" + practice.digest([row["id"], event_id])[:32]
    with db.atomic():
        db.trajectory_records().record_observation(oid, row["id"], event_id, practice.canonical(payload), digest, at)
    return oid


def observe_facts(borrow_id: str, situation: dict, receipt: dict) -> dict:
    """Called only by the trusted observation adapter, never a worker assertion."""
    from ..storage import database as db
    from . import beacon, practice

    normalized = beacon.normalize_situation(situation)
    beacon._validate_receipt(receipt)
    facts = normalized["facts"]
    evidence = normalized["fact_evidence"]
    if any(value is not None and fact not in evidence for fact, value in facts.items()):
        raise ValueError("trajectory observations require per-fact adapter evidence")
    at = db.now()
    payload = {"kind": "trusted_fact_observation", "situation": normalized, "receipt": receipt}
    identifiers = []
    for row in db.trajectory_records().plans_for_borrow(borrow_id):
        _plan(row)
        if row["created_at"] <= at <= row["expires_at"]:
            identifiers.append(_observe(row, "facts:" + practice.digest(receipt), payload, at))
    return {"borrow_id": borrow_id, "observation_ids": identifiers, "semantic_facts_invented": False}


def invalidate_facts(borrow_id: str, situation: dict, revision_sha256: str) -> dict:
    """Clear leased facts from an exact committed revision; never assert a value.

    Every active plan receives this event, including the new revision's plan.
    A successful observation separately proves its non-null values afterwards.
    """
    from ..storage import database as db
    from . import borrows, practice

    revision = next((r for r in borrows.delivery_history(borrow_id) if r["sha256"] == revision_sha256), None)
    if revision is None or practice.digest(situation) != practice.digest(revision["situation"]):
        raise ValueError("trajectory invalidation requires exact durable revision")
    clear = sorted(k for k, v in revision["situation"]["facts"].items() if v is None)
    payload = {"kind": "trusted_fact_invalidation", "revision_sha256": revision_sha256, "clear_facts": clear}
    at, identifiers = db.now(), []
    for row in db.trajectory_records().plans_for_borrow(borrow_id):
        _plan(row)
        if row["created_at"] <= at <= row["expires_at"]:
            identifiers.append(_observe(row, "invalidate:" + revision_sha256, payload, at))
    return {"borrow_id": borrow_id, "observation_ids": identifiers, "semantic_facts_invented": False}


def report_step(borrow_id: str, report_id: str, report: dict) -> dict:
    """Link terminal claim to a plan authored before work; never create it late."""
    from ..storage import database as db

    linked = []
    at = db.now()
    for row in db.trajectory_records().plans_for_borrow(borrow_id):
        plan = _plan(row)
        step = next(
            (
                s
                for s in plan["steps"]
                if s["artifact_id"] == report["artifact_id"] and s["version"] == report["version"] and s["content_sha256"] == report["content_sha256"]
            ),
            None,
        )
        if step:
            linked.append(
                _observe(
                    row,
                    "report:" + report_id,
                    {
                        "kind": "application_claim",
                        "step_id": step["step_id"],
                        "report_id": report_id,
                        "report": report,
                        "expired": at > row["expires_at"],
                        "independent_proof": False,
                    },
                    at,
                )
            )
    return {"plan_linked": bool(linked), "observation_ids": linked, "reason": None if linked else "no_preregistered_plan"}


def _conditions(steps: list[dict], facts: dict) -> dict[str, tuple[list[dict], list[dict]]]:
    """Evaluate the same dependency alternatives for transitions and reported actions."""
    from . import beacon

    complete: dict[str, str] = {}
    checks = {}
    for step in steps:

        def condition(c: dict, stage: str) -> dict:
            return {"condition_id": c.get("id") or c["fact"], "stage": stage, **beacon.evaluate_condition(c, facts)}

        guards = [condition(c, "guard") for c in step["guard"] + step["external_guards"]]
        for alt in step.get("alternative_guards", []):
            item = condition(alt["condition"], "guard")
            predecessor = complete.get(alt["step_id"], "unknown")
            alternatives = (predecessor, item["state"])
            item.update(
                alternative_to=alt["step_id"],
                predecessor_state=predecessor,
                alternative_state=item["state"],
                state="true" if "true" in alternatives else "unknown" if "unknown" in alternatives else "false",
            )
            guards.append(item)
        outcomes = [condition(c, "post") for c in step["expected_observation"]]
        terms = [v["state"] for v in guards + outcomes]
        terms.extend(complete.get(p, "unknown") for p in step["must_follow"])
        if not outcomes or step["unavailable_dependencies"]:
            terms.append("unknown")
        complete[step["step_id"]] = "false" if "false" in terms else "unknown" if "unknown" in terms else "true"
        checks[step["step_id"]] = guards, outcomes
    return checks


def evaluate(plan_id: str, *, now: float | None = None) -> dict:
    """Replay expected guards/partial order and observations deterministically."""
    from ..storage import database as db
    from . import practice

    now = db.now() if now is None else now
    row, observed = db.trajectory_records().observed_plan(plan_id, now)
    if not row:
        raise ValueError("trajectory plan missing")
    plan = _plan(row)
    states = {s["step_id"]: {"state": "awaiting_observation", "goal": s["goal"]} for s in plan["steps"]}
    facts: dict = {}
    fact_expiry: dict[str, float] = {}
    first, claimed_first, transitions = None, None, []
    for event in observed:
        payload = json.loads(event["payload_json"])
        if practice.digest(payload) != event["payload_sha256"]:
            raise ValueError("trajectory observation integrity failure")
        if payload["kind"] in {"trusted_fact_observation", "trusted_fact_invalidation"}:
            if payload["kind"] == "trusted_fact_invalidation":
                for fact in payload["clear_facts"]:
                    facts.pop(fact, None)
                    fact_expiry.pop(fact, None)
            else:
                observed = payload["situation"]
                # Observations are full state snapshots. Explicit unknown clears
                # older evidence instead of letting a prior lease survive.
                for fact, value in observed["facts"].items():
                    proof = observed["fact_evidence"].get(fact)
                    if value is None:
                        facts.pop(fact, None)
                        fact_expiry.pop(fact, None)
                    elif proof:
                        facts[fact], fact_expiry[fact] = value, proof["expires_at"]
            current_facts = {k: v for k, v in facts.items() if fact_expiry[k] >= event["observed_at"]}
            checks = _conditions(plan["steps"], current_facts)
            for step in plan["steps"]:
                guard_checks, post_checks = checks[step["step_id"]]
                guard = [x["state"] for x in guard_checks]
                outcomes = [x["state"] for x in post_checks]
                predecessors = all(states.get(p, {}).get("state") == "observed_complete" for p in step["must_follow"])
                state = (
                    "dependency_missing"
                    if step["unavailable_dependencies"]
                    else "guard_blocked"
                    if "false" in guard
                    else "awaiting_observation"
                    if "unknown" in guard
                    else "awaiting_predecessor"
                    if not predecessors
                    else "observed_complete"
                    if outcomes and all(v == "true" for v in outcomes)
                    else "ready"
                )
                if state != states[step["step_id"]]["state"]:
                    transitions.append(
                        {
                            "step_id": step["step_id"],
                            "from": states[step["step_id"]]["state"],
                            "to": state,
                            "observation_id": event["id"],
                            "observed_at": event["observed_at"],
                        }
                    )
                states[step["step_id"]] = {
                    "state": state,
                    "goal": step["goal"],
                    "guards": guard,
                    "expected_observations": outcomes,
                    "observation_id": event["id"],
                }
        elif payload["kind"] == "application_claim":
            report = payload["report"]
            step = next(s for s in plan["steps"] if s["step_id"] == payload["step_id"])
            current_facts = {k: v for k, v in facts.items() if fact_expiry[k] >= event["observed_at"]}
            guard_checks, post_checks = _conditions(plan["steps"], current_facts)[step["step_id"]]
            violated = [c for c in guard_checks + post_checks if c["state"] == "false"]
            if report["applied"] and not payload["expired"] and violated and first is None:
                first = {
                    "step_id": payload["step_id"],
                    "report_id": payload["report_id"],
                    "conditions": violated,
                    "cause": "observed_guard_or_postcondition_mismatch",
                    "fact_evidence_verified": True,
                    "application_is_consumer_claim": True,
                    "observed_at": event["observed_at"],
                }
            if report["applied"] and (report["cause"] != "none" or any(o["status"] != "met" for o in report["post_observations"])):
                claim = {
                    "step_id": payload["step_id"],
                    "report_id": payload["report_id"],
                    "cause": report["cause"],
                    "mismatch_step": report["mismatch_step"],
                    "expired": payload["expired"],
                    "independent_proof": False,
                }
                if claimed_first is None:
                    claimed_first = claim
                # Local success/failure scoring remains exclusively practice.py.
                states[payload["step_id"]]["application_claim"] = claim
    expired = now > row["expires_at"]
    if expired:
        for step_state in states.values():
            step_state["evidence_expired"] = True
    live_facts = {k: v for k, v in facts.items() if fact_expiry[k] >= now}
    checks = _conditions(plan["steps"], live_facts)
    for step in plan["steps"]:
        latest = states[step["step_id"]]
        latest["current_guards"] = [x["state"] for x in checks[step["step_id"]][0]]
        latest["current_observations"] = [x["state"] for x in checks[step["step_id"]][1]]
        latest["historical_completion"] = latest["state"] == "observed_complete"
        latest["reobservation_required"] = expired or "unknown" in latest["current_guards"] + latest["current_observations"]
        latest["currently_confirmed"] = (
            latest["historical_completion"]
            and not expired
            and all(v == "true" for v in latest["current_guards"] + latest["current_observations"])
            and all(states[p]["currently_confirmed"] for p in step["must_follow"])
        )
    return {
        "plan_id": plan_id,
        "plan_sha256": row["plan_sha256"],
        "steps": states,
        "transitions": transitions,
        "first_confirmed_divergence": first,
        "first_claimed_divergence": claimed_first,
        "expired": expired,
        "arbitrary_trajectory_predicted": False,
        "practice_policy_changed": False,
    }


def expectation(delivered: dict) -> dict:
    """Build the expected application trajectory and digest from the delivered artifact."""
    from . import practice

    contract = delivered.get("beacon") or {}
    if not contract.get("post"):
        raise ValueError("accepted postconditions required for trajectory monitoring")
    value = {
        "artifact_id": delivered["id"],
        "version": delivered["version"],
        "content_sha256": practice.content_hash(delivered),
        "address": contract["address"],
        "pre": contract.get("pre", []),
        "post": contract["post"],
        "dependencies": _dependencies(delivered),
    }
    if delivered.get("source_section"):
        value["source_section"] = delivered["source_section"]
    return {**value, "expectation_sha256": practice.digest(value)}


def compare(delivered: dict, report: dict) -> dict:
    """Compare the declared application trajectory with the observed conditions in a report."""
    from . import practice

    expected = expectation(delivered)
    decision = practice.validate_report(report, delivered)
    differences = []
    for stage in ("pre", "post"):
        observations = {o["condition_id"]: o for o in report[stage + "_observations"]}
        for condition in expected[stage]:
            cid = condition.get("id") or condition["fact"]
            observed = observations.get(cid, {"status": "unknown", "evidence": []})
            if observed["status"] != "met":
                differences.append(
                    {"stage": stage, "condition_id": cid, "expected": condition, "observed": observed["status"], "evidence": observed["evidence"]}
                )
    return {
        "schema": "declared-trajectory-v1",
        "expectation": expected,
        "applied": report["applied"],
        "differences": differences,
        "cause_claim": report["cause"],
        "mismatch_step": report["mismatch_step"],
        "coverage": decision["coverage"],
        "fulfilled_fraction": decision["fulfilled_fraction"],
        "local_result": decision["result"],
        "claim_is_independent_proof": False,
        "task_outcome_used_for_attribution": False,
        "practice_policy_changed": False,
    }
