"""Owner-run condensation stage: frozen exact-version pairs, one strong-model call per group."""

from __future__ import annotations

import json
from collections import Counter

from ..foundation import config
from ..storage import database as db
from ..models import llm
from . import memory, operations, mutation_ops
from ..foundation.failure_codes import error_detail
from ..foundation.runtime_io import is_sha256


CONDENSE_SYSTEM = """[CONDENSATION] You are Era's second-stage experience encoder. The inputs are
verified artifacts from the same class that agents repeatedly applied together in
successful tasks. Combine them into one executable skill. Write a step-by-step
procedure grounded in the inputs. Preserve tool names, formats, conditions and
limits. Include only source-supported steps. Make the procedure shorter than
the combined sources and explicit enough for a weaker model to execute.
Write in the language of the inputs, not in the language of this instruction. Where an input
gives an identifier, name or amount only as an example, write a placeholder such as <order_id> and
show the format. Keep literal values that the procedure requires: field names, error codes,
algorithm names and the exact string layout. Do not repeat a step that two inputs share.
Return JSON only with these fields: title (up to 90 characters, starting with
the literal "Навык:"), body (the procedure), preconditions (one line), and
insufficient (false, or a string explaining why the inputs cannot be combined)."""


# Owner-controlled consolidation of jointly applied experience.
STAGE_POLICY = {
    "schema": "condensation-stage-v1",
    "min_co_applied": 3,
    "max_groups": 10,
    "max_source_chars": 12000,
    "max_calls": 50,
    "max_tokens": 250000,
    "timeout_s": 900,
    "source_credit": "no_inherited_practice_or_author_credit",
}


def _stage_policy(policy: dict | None) -> dict:
    value = {**STAGE_POLICY, **(policy or {})}
    if set(value) != set(STAGE_POLICY) or value["schema"] != STAGE_POLICY["schema"]:
        raise ValueError("unsupported condensation stage policy")
    for key in ("min_co_applied", "max_groups", "max_source_chars", "max_calls", "max_tokens"):
        if type(value[key]) is not int or value[key] < 1:
            raise ValueError("positive condensation integer cap required")
    if value["min_co_applied"] < 3:
        raise ValueError("empirical_condensation_requires_at_least_three_coapplications")
    if value["max_groups"] > 100 or value["max_source_chars"] > 12000:
        raise ValueError("condensation bounds exceeded")
    timeout = value["timeout_s"]
    if type(timeout) not in (float, int) or not 0 < timeout < float("inf"):
        raise ValueError("positive finite condensation timeout required")
    if value["source_credit"] != STAGE_POLICY["source_credit"]:
        raise ValueError("source practice must not be inherited")
    return value


def _compatible(contracts: list[dict]) -> bool:
    from . import beacon

    by_fact: dict[str, list[dict]] = {}
    for contract in contracts:
        for condition in contract["pre"]:
            by_fact.setdefault(condition["fact"], []).append(condition)
    for fact, conditions in by_fact.items():
        # Operators form finite equality sets or intervals. Their endpoints,
        # outside witnesses and named values suffice to check conjunction.
        witnesses = [True, False, 0, 1, -1, "__unmentioned_value__"]
        for condition in conditions:
            values = condition.get("value")
            values = values if isinstance(values, list) else [values]
            for value in values:
                witnesses.append(value)
                if type(value) in (int, float):
                    witnesses.extend([value - 1, value + 1])
        bounds = sorted({v for v in witnesses if type(v) is int or type(v) is float})
        witnesses.extend(a / 2 + b / 2 for a, b in zip(bounds, bounds[1:]))
        if not any(all(beacon.evaluate_condition(cond, {fact: value})["state"] == "true" for cond in conditions) for value in witnesses if value is not None):
            return False
    return True


def stage_candidates(policy: dict | None = None) -> list[dict]:
    """Frozen exact-version pairs, from addressed verified local successes only."""
    from . import practice, provenance, long_experience

    policy = _stage_policy(policy)
    store = db.condense_records()
    batches: dict[str, list[tuple[str, int, str]]] = {}
    for row in store.verified_applications():
        batches.setdefault(row["borrow_id"], []).append((row["artifact_id"], row["artifact_version"], row["content_sha256"]))
    counts: Counter[tuple[tuple[str, int, str], ...]] = Counter()
    for batch in batches.values():
        for i, first in enumerate(batch):
            for second in batch[i + 1 :]:
                counts[tuple(sorted((first, second)))] += 1
    candidates = []
    for refs, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        if count < policy["min_co_applied"]:
            continue
        sources, reason = [], ""
        for aid, version, sha in refs:
            source = store.artifact(aid)
            if (
                not source
                or source["version"] != version
                or practice.content_hash(dict(source)) != sha
                or source["retired"]
                or source["status"] not in (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON)
                or source["valid_from"] is not None
                and source["valid_from"] > db.now()
                or source["valid_until"] is not None
                and source["valid_until"] < db.now()
                or source["origin"] == "конденсат"
                or not provenance.is_usable(aid)["usable"]
            ):
                reason = "source_changed_or_ineligible"
                break
            artifact = dict(source)
            reference = long_experience.section_reference(aid)
            if reference:
                artifact["source_section"] = reference
            sources.append(artifact)
        if reason:
            candidates.append({"refs": refs, "co_applied": count, "reason": reason})
            continue
        contracts = [json.loads(a["beacon_json"] or "{}") for a in sources]
        if any(a["class_key"] != sources[0]["class_key"] or a["env"] != sources[0]["env"] for a in sources):
            reason = "different_class_or_environment"
        elif any(not b or not b.get("post") for b in contracts):
            reason = "missing_addressed_contract"
        elif any(b["address"] != contracts[0]["address"] for b in contracts):
            reason = "different_functional_address"
        elif not _compatible(contracts):
            reason = "incompatible_preconditions"
        elif any(len(a["body"]) > policy["max_source_chars"] for a in sources):
            # Addressed source ingestion now publishes bounded exact ranges.
            # An old/unbound oversized row must first pass that admission,
            # never receive an unreviewed summary or enlarged context here.
            reason = "source_requires_addressed_range_admission"
        elif store.existing_pair(sources[0]["id"], sources[1]["id"]):
            reason = "already_condensed"
        candidates.append({"refs": refs, "artifacts": sources, "co_applied": count, "reason": reason})
    return candidates


def group_references(group: dict) -> list[dict]:
    """Project source artifact IDs, versions and content hashes from a candidate group."""
    return [{"artifact_id": aid, "version": version, "content_sha256": sha} for aid, version, sha in group["refs"]]


def pending_groups(policy: dict | None = None) -> list[dict]:
    """Read candidate identities and eligibility, without claiming or generating."""
    from . import practice

    return [
        {"source_refs": group_references(group), "co_applied": group["co_applied"], "reason": group["reason"], "input_sha256": practice.digest(group)}
        for group in stage_candidates(policy)
    ]


def validate_selection(selected_groups: list[dict], *, max_groups: int) -> list[dict]:
    """Bind selected exact-version pairs, preserving the existing eligibility gate."""
    from . import practice

    if not isinstance(selected_groups, list) or not selected_groups or len(selected_groups) > max_groups:
        raise ValueError("explicit_bounded_condensation_selection_required")
    result, seen = [], set()
    for item in selected_groups:
        if (
            not isinstance(item, dict)
            or set(item) != {"source_refs", "input_sha256"}
            or not isinstance(item["source_refs"], list)
            or len(item["source_refs"]) != 2
            or not isinstance(item["input_sha256"], str)
            or not is_sha256(item["input_sha256"])
        ):
            raise ValueError("exact_condensation_selection_required")
        refs = item["source_refs"]
        for ref in refs:
            if (
                not isinstance(ref, dict)
                or set(ref) != {"artifact_id", "version", "content_sha256"}
                or not isinstance(ref["artifact_id"], str)
                or not ref["artifact_id"]
                or len(ref["artifact_id"]) > 200
                or type(ref["version"]) is not int
                or ref["version"] < 1
                or not is_sha256(ref["content_sha256"])
            ):
                raise ValueError("exact_condensation_source_reference_required")
        if refs[0]["artifact_id"] >= refs[1]["artifact_id"]:
            raise ValueError("distinct_canonical_condensation_pair_required")
        key = practice.digest(refs)
        if key in seen:
            raise ValueError("duplicate_condensation_selection")
        seen.add(key)
        result.append({"source_refs": [dict(ref) for ref in refs], "input_sha256": item["input_sha256"]})
    return result


def _selected_groups(selection: list[dict], policy: dict) -> list[dict]:
    from . import practice

    current = {practice.digest(group_references(group)): group for group in stage_candidates(policy)}
    result = []
    for item in selection:
        group = current.get(practice.digest(item["source_refs"]))
        if group is None or group["reason"] or practice.digest(group) != item["input_sha256"]:
            raise ValueError("selected_condensation_group_changed_or_ineligible")
        result.append(group)
    return result


def _inherit_conditions(contract: dict, source_id: str, previous: dict) -> None:
    """Copy a source's pre and post conditions into the condensate, keeping the source ID in each condition ID.

    A precondition that another source already contributed is stated once. Postconditions stay per source.
    """
    for name in ("pre", "post"):
        for index, cond in enumerate(previous[name]):
            item = dict(cond)
            if name == "pre" and any(
                json.dumps({k: v for k, v in other.items() if k != "id"}, sort_keys=True, allow_nan=False)
                == json.dumps({k: v for k, v in item.items() if k != "id"}, sort_keys=True, allow_nan=False)
                for other in contract["pre"]
            ):
                continue
            item["id"] = source_id + ":" + (item.get("id") or str(index))
            contract[name].append(item)


def _stage_prepare(group: dict, oid: str) -> tuple[dict | None, str]:
    from . import practice, judges, long_experience, provenance

    sources = group["artifacts"]
    contracts = [json.loads(a["beacon_json"]) for a in sources]
    bindings: dict[str, dict] = {}
    for contract in contracts:
        for binding in contract.get("observations", []):
            fact = binding["fact"]
            if fact in bindings and practice.canonical(bindings[fact]) != practice.canonical(binding):
                return None, "conflicting_observation_sources"
            bindings[fact] = binding
    contract = {"schema": "beacon-v1", "address": contracts[0]["address"], "pre": [], "post": [], "dependencies": [], "coverage": []}
    if bindings:
        contract["observations"] = list(bindings.values())
    for source, previous in zip(sources, contracts):
        _inherit_conditions(contract, source["id"], previous)
        for name in ("dependencies", "coverage"):
            for item in previous[name]:
                if all(practice.canonical(item) != practice.canonical(old) for old in contract[name]):
                    contract[name].append(item)
        for item in source.get("source_section", {}).get("dependencies", []):
            if all(practice.canonical(item) != practice.canonical(old) for old in contract["dependencies"]):
                contract["dependencies"].append(item)
    # Sources are provenance; only their external execution deps are inherited.
    contract["dependencies"] = [d for d in contract["dependencies"] if d["artifact_id"] not in {a["id"] for a in sources}]
    from . import beacon

    try:
        beacon.validate_metadata(contract)
    except ValueError as exc:
        return None, "combined_contract_invalid:" + str(exc)
    obligations = []
    for source, source_contract in zip(sources, contracts):
        ref = source.get("source_section")
        suffix = ":range:" + str(ref["start"]) + ":" + str(ref["end"]) + ":" + ref["part_sha256"] if ref else ":procedure"
        obligations.append({"id": source["id"] + suffix, "text": source["body"], "sources": [source["id"]]})
        if ref:
            for index, item in enumerate(ref["obligations"]):
                obligations.append(
                    {
                        "id": source["id"] + ":source-obligation:" + str(index),
                        "text": practice.canonical(
                            {"source_sha256": ref["source_sha256"], "range": [ref["start"], ref["end"]], "part_sha256": ref["part_sha256"], **item}
                        ),
                        "sources": [source["id"]],
                    }
                )
            for index, item in enumerate(ref.get("global_contract", {}).get("obligations", [])):
                obligations.append(
                    {
                        "id": source["id"] + ":global-obligation:" + str(index),
                        "text": practice.canonical({"source_sha256": ref["source_sha256"], "global_contract_sha256": ref["global_contract"]["sha256"], **item}),
                        "sources": [source["id"]],
                    }
                )
        for kind in ("pre", "post", "dependencies"):
            for index, condition in enumerate(source_contract[kind]):
                obligations.append({"id": source["id"] + ":" + kind + ":" + str(index), "text": practice.canonical(condition), "sources": [source["id"]]})
    out = llm.ask_role_json(
        "condense",
        "strong",
        CONDENSE_SYSTEM + "\nAlso return obligations, an array of {id,text,sources}. "
        "Keep each original obligation ID and give a brief, nonempty description of its implementation. "
        "sources must list exact source IDs. Preserve every condition, exception and required step.",
        practice.canonical({"sources": sources, "obligations": obligations}),
        model=config.role_models().foundation,
    )
    if out.get("insufficient"):
        return None, "generation_insufficient"
    if not isinstance(out.get("title"), str) or not isinstance(out.get("body"), str) or not out["title"].strip() or not out["body"].strip():
        return None, "generation_empty"
    if len(out["body"]) >= sum(len(a["body"]) for a in sources):
        return None, "not_compressed"
    mapping = out.get("obligations")
    if (
        not isinstance(mapping, list)
        or len(mapping) != len(obligations)
        or {m.get("id") for m in mapping if isinstance(m, dict)} != {o["id"] for o in obligations}
    ):
        return None, "obligation_coverage_missing"
    for m in mapping:
        original = next(o for o in obligations if o["id"] == m["id"])
        if set(m) != {"id", "text", "sources"} or not isinstance(m["text"], str) or not m["text"].strip() or m["sources"] != original["sources"]:
            return None, "obligation_mapping_invalid"
    with db.atomic():
        for source in sources:
            live = memory.artifact_view(source["id"])
            if (
                not live
                or provenance.source_revision(live) != provenance.source_revision(source)
                or source.get("source_section") != long_experience.section_reference(source["id"])
            ):
                raise ValueError("source changed before generation publication")
        db.ensure_author("era-condenser", "энкодер-конденсации", "agent")
        aid = memory.create_artifact(
            "skill",
            sources[0]["class_key"],
            sources[0]["env"],
            out["title"][:200],
            out["body"],
            str(out.get("preconditions") or ""),
            "era-condenser",
            config.ST_NEW,
            pre=[p for a in sources for p in json.loads(a["pre_json"] or "[]")],
            origin="конденсат",
            beacon=contract,
        )
        operations.checkpoint(oid, "candidate", {"candidate_id": aid, "candidate_sources": [a["id"] for a in sources]})
    panel = judges.prepare_panel(
        aid,
        journal=practice.canonical(
            {
                "sources": sources,
                "mapping": mapping,
                "requirements": "Check every mandatory step, exception, pre, post and dependency; shorter alone is insufficient.",
            }
        ),
        fail_closed=True,
    )
    return {"artifact_id": aid, "sources": sources, "mapping": mapping, "panel": panel}, ""


def run_stage(stage_id: str, policy: dict | None = None, *, selected_groups: list[dict] | None = None) -> dict:
    """One declared wave boundary; unknown paid work is never dispatched twice."""
    from era.experience import practice, provenance, judges
    from era.storage import condensation_store
    from ..foundation.llm_errors import LLMAdmissionError

    policy = _stage_policy(policy)
    if not isinstance(stage_id, str) or not stage_id or len(stage_id) > 200 or operations.held_out():
        raise ValueError("live identified condensation stage required")
    payload = {"stage_id": stage_id, "policy": policy}
    selection = None
    if selected_groups is not None:
        selection = validate_selection(selected_groups, max_groups=policy["max_groups"])
        payload["selected_groups"] = selection
    oid, admitted, replay = operations.begin("condensation_stage", "condensation_stage:" + stage_id, payload)
    if not admitted:
        if replay is None:
            raise RuntimeError("condensation_stage_replay_missing")
        return replay
    created, deferred, candidates = [], [], []
    candidate_id = None
    try:
        with llm.call_scope(
            operation_id=oid, execution_id=oid, phase="mutation", max_calls=policy["max_calls"], max_tokens=policy["max_tokens"], timeout_s=policy["timeout_s"]
        ) as scope:
            candidates = _selected_groups(selection, policy) if selection is not None else stage_candidates(policy)
            revision = practice.digest(candidates)
            operations.checkpoint(
                oid,
                "snapshot",
                {
                    "input_revision": revision,
                    "candidate_snapshot": candidates,
                    "model": config.role_models().foundation,
                    "panel_models": config.role_models().judges,
                },
            )
            attempted = 0
            for index, group in enumerate(candidates):
                refs = group["refs"]
                if group["reason"] or attempted >= policy["max_groups"]:
                    deferred.append({"refs": refs, "reason": group["reason"] or "group_budget"})
                    continue
                with db.atomic():
                    if selection is not None:
                        group = _selected_groups([selection[index]], policy)[0]
                    input_sha = practice.digest(group)
                    reference = {"source_refs": group_references(group), "input_sha256": input_sha}
                    if not condensation_store.claim_group(practice.digest(reference["source_refs"]), practice.digest([input_sha, policy]), oid):
                        deferred.append({"refs": refs, "reason": "group_previously_claimed"})
                        continue
                    operations.checkpoint(oid, "dispatch_intent", {"selected_group": reference, "input_sha256": input_sha})
                attempted += 1
                prepared, reason = _stage_prepare(group, oid)
                if prepared is None:
                    deferred.append({"refs": refs, "reason": reason})
                    continue
                candidate_id = prepared["artifact_id"]
                with db.atomic():
                    condensation_store.assert_group_owner(practice.digest(reference["source_refs"]), practice.digest([input_sha, policy]), oid)
                    provenance.attach(candidate_id, prepared["sources"], obligations=prepared["mapping"])
                    panel = judges.apply_panel(candidate_id, prepared["panel"], reward_author=False)
                    for source in prepared["sources"]:
                        db.condense_records().link_source(source["id"], candidate_id, "condensed_into")
                    created.append(
                        {
                            "artifact_id": candidate_id,
                            "source_refs": refs,
                            "panel": panel,
                            "practice_inherited": False,
                            "source_author_credit": False,
                            "downstream_training_exposures": 0,
                        }
                    )
                    candidate_id = None
                    operations.checkpoint(oid, "groups_completed", {"candidate_id": None, "created": created, "deferred": deferred})
            status = "no_eligible_candidates" if not candidates else ("completed_with_deferred" if deferred else "completed")
            with db.atomic():
                return operations.complete(
                    oid,
                    {
                        "stage_id": stage_id,
                        "status": status,
                        "evaluation_complete": True,
                        "input_revision": revision,
                        "candidate_count": len(candidates),
                        "created": created,
                        "deferred": deferred,
                        "policy": policy,
                        "usage": mutation_ops.known_usage(oid, scope),
                        "native_executions": 0,
                        "sources_preserved": True,
                    },
                )
    except LLMAdmissionError as exc:
        try:
            usage = mutation_ops.known_usage(oid)
        except Exception as usage_error:
            return operations.fail(oid, "unknown", getattr(usage_error, "error_type", type(usage_error).__name__), error_detail(usage_error))
        saved = operations.data(oid)
        with db.atomic():
            candidate_id = saved.get("candidate_id")
            mutation_ops.quarantine_artifact(candidate_id)
            return operations.complete(
                oid,
                {
                    "stage_id": stage_id,
                    "status": "completed_with_deferred",
                    "evaluation_complete": True,
                    "input_revision": saved.get("input_revision"),
                    "candidate_count": len(candidates),
                    "created": created,
                    "deferred": deferred
                    + [
                        {
                            "reason": exc.error_type,
                            "candidate_id": candidate_id,
                            "unprocessed_refs": [g["refs"] for g in candidates if g["refs"] not in [x["source_refs"] for x in created]],
                        }
                    ],
                    "policy": policy,
                    "usage": usage,
                    "sources_preserved": True,
                    "native_executions": 0,
                },
            )
    except Exception as exc:
        if isinstance(exc, ValueError) and str(exc) == "selected_condensation_group_changed_or_ineligible":
            return operations.complete(
                oid,
                {
                    "stage_id": stage_id,
                    "status": "completed_with_deferred",
                    "evaluation_complete": False,
                    "created": created,
                    "deferred": deferred + [{"reason": "selection_changed", "refresh_required": True}],
                    "sources_preserved": True,
                    "native_executions": 0,
                },
            )
        operations.checkpoint(
            oid, "interrupted", {"candidate_id": candidate_id or operations.data(oid).get("candidate_id"), "created": created, "deferred": deferred}
        )
        return operations.fail(oid, "unknown", getattr(exc, "error_type", type(exc).__name__), error_detail(exc))
