"""Build complete responses and their evidence without holding a journal write transaction."""

from collections import Counter
from itertools import combinations
from dataclasses import dataclass
import copy
import hashlib
import math
import time

from era.foundation.autonomy_journal import canonical, cleaned, digest
from typing import cast
from era.retrieval.query_selection import estimate_tokens, missing_by_category, project_material
from era.retrieval.query_types import DeliveredMaterial, PreparedQuery, QueryTask, ResponseSize, SelectorProjection, WorkerResponse, wire_object


# Legacy audit limits remain importable; new task quotas default to None.
OWNER_DIAGNOSTIC_FIELDS = ("rejections", "root_rejections", "catalog_admission_rejections")
OWNER_SELECTION_FIELDS = OWNER_DIAGNOSTIC_FIELDS + ("candidate_materials", "delivery_bundles", "fa_trace", "semantic_clarifications")


def _retrieval_counts(result: dict[str, object], *, external: bool = False) -> dict[str, int | None]:
    counts = result.get("retrieval_counts", {})
    if not isinstance(counts, dict) or any(
        not isinstance(key, str)
        or (value is None and key not in {"provider_attempts", "provider_dispatches"})
        or (value is not None and (type(value) is not int or value < 0))
        for key, value in counts.items()
    ):
        raise ValueError("invalid_query_backend_counts")
    if external and not {"addressing_model_requests", "provider_attempts"} <= counts.keys():
        raise ValueError("query_external_selection_counts_required")
    return {"addressing_model_requests": 0, "provider_attempts": 0, "native_commands": 0, **counts}


def _number(value: object, name: str) -> int | float:
    if (type(value) is not int and type(value) is not float) or not math.isfinite(value):
        raise ValueError("invalid_" + name)
    return value


def _selection_diagnostics(result: dict[str, object], trace_id: str, trace_sha256: str) -> dict[str, object]:
    """Compact worker summaries; exact per-card diagnostics stay owner-side."""
    counts, reasons = {}, {}
    for field in OWNER_DIAGNOSTIC_FIELDS:
        rows = result.get(field, {})
        if not isinstance(rows, dict):
            raise ValueError("invalid_query_backend_diagnostics")
        counts[field] = len(rows)
        summary: Counter[str] = Counter()
        for values in rows.values():
            if not isinstance(values, list) or any(not isinstance(reason, str) for reason in values):
                raise ValueError("invalid_query_backend_diagnostics")
            for reason in values:
                summary[reason.split(":", 1)[0][:100]] += 1
        ordered = sorted(summary.items())
        reasons[field] = dict(ordered[:32])
        if len(ordered) > 32:
            reasons[field]["other_reason_occurrences"] = sum(count for _, count in ordered[32:])
    return {
        "trace_event_id": trace_id,
        "trace_sha256": trace_sha256,
        "counts": counts,
        "reasons_summary": reasons,
        "reason_summary_type": "bounded_reason_code_counts",
        "omitted_fields": [field for field in OWNER_DIAGNOSTIC_FIELDS if field in result],
    }


def _abstain_for_budget(response: WorkerResponse) -> None:
    response.update(
        {
            "status": "abstain",
            "outcome": "budget_exhausted",
            "materials": [],
            "material_manifest": [],
            "required_checks": [],
            "clarifications": [],
            "missing_facts": [],
            "missing_capabilities": [],
            "missing_intent": [],
            "applicability": {},
            "coverage": [],
            "coverage_gaps": [],
        }
    )


def _seal_response(response: dict[str, object], hash_field: str = "response_sha256") -> int:
    """Hash and charge the exact full canonical UTF-8 payload, hash included."""
    response[hash_field] = "0" * 64
    # Callers install this exact size record before the first sealing pass.
    size = cast(ResponseSize, response["response_size"])
    # Updating the decimal charge can itself change encoded length. The hash
    # has fixed width, so this short fixed point yields the exact final charge.
    for _ in range(8):
        tokens = estimate_tokens(response)
        if size.get("charged_tokens") == tokens:
            break
        size["charged_tokens"] = tokens
    else:
        raise ValueError("query_response_size_did_not_stabilize")
    response.pop(hash_field)
    response[hash_field] = digest(response)
    assert tokens == estimate_tokens(response)
    return tokens


def _fit_response(response: WorkerResponse, limit: int | None) -> int:
    """Seal exact size, enforcing a quota only in explicit legacy bounded mode."""
    response["response_size"] = {"limit_tokens": limit, "charged_tokens": 0, "estimate_type": "utf8_json_bytes_div_4_ceiling"}
    tokens = _seal_response(wire_object(response))
    if limit is None:
        return tokens
    original_clarifications = len(response["clarifications"])
    mandatory = 1 if response.get("status") == "needs_clarification" else 0
    while tokens > limit and len(response["clarifications"]) > mandatory:
        response["clarifications"] = response["clarifications"][:-1]
        response["selection_diagnostics"]["clarifications_omitted_for_budget"] = original_clarifications - len(response["clarifications"])
        tokens = _seal_response(wire_object(response))
    if tokens <= limit and len(response["clarifications"]) >= mandatory:
        return tokens
    # Never truncate a body, selected dependency closure, or required-check
    # set. The full candidate bundle remains in the immutable owner trace.
    omitted = {
        "materials": len(response.get("materials", [])),
        "required_checks": len(response.get("required_checks", [])),
        "clarifications": original_clarifications,
    }
    _abstain_for_budget(response)
    if "address_options" in response:
        response["address_options"] = []
    response["selection_diagnostics"]["bundle_omission"] = {"reason": "complete_material_and_check_bundle_exceeds_full_response_budget", "counts": omitted}
    if "budget" in response:
        response["budget"] = {**response["budget"], "estimated_tokens": 0}
    if "stage_counts" in response:
        response["stage_counts"] = {**response["stage_counts"], "selected_materials": 0}
    tokens = _seal_response(wire_object(response))
    if tokens > limit:
        raise ValueError("query_response_budget_too_small")
    return tokens


def _bundle_projection(response: WorkerResponse, result: SelectorProjection, roots: set[str], members: set[str], coverage: set[str]) -> WorkerResponse:
    """Project whole source materials and deduplicate checks by explicit refs."""
    out = copy.deepcopy(response)
    checks, materials = {}, []
    for aid in sorted(members):
        full = result["candidate_materials"][aid]
        material = project_material(wire_object(full))
        references = []
        for check in material.pop("required_checks", []):
            bound = {"material_id": aid, **check}
            reference = digest(bound)[:24]
            checks[reference] = {"check_id": reference, **bound}
            references.append(reference)
        material["required_check_refs"] = sorted(set(references))
        material["role"] = "answer" if aid in roots else "dependency"
        if aid not in roots:
            material["coverage"] = []
        material.pop("material_sha256")
        material["material_sha256"] = digest(material)
        materials.append(material)
        if full.get("valid_until") is not None:
            out["valid_until"] = min(out["valid_until"], _number(full["valid_until"], "material_valid_until"))
    out["materials"] = cast(list[DeliveredMaterial], materials)
    out["material_manifest"] = [{"id": m["id"], "version": m["version"], "body_sha256": m["body_sha256"], "material_sha256": digest(m)} for m in materials]
    out["required_checks"] = [checks[k] for k in sorted(checks)]
    out["required_checks_schema"] = "material_required_check_refs_resolve_to_response_checks_v1"
    out["applicability"] = {m["id"]: m["applicability"] for m in materials}
    missing = missing_by_category(checks.values())
    out["missing_facts"] = missing["missing_facts"]
    out["missing_capabilities"] = missing["missing_capabilities"]
    out["missing_intent"] = missing["missing_intent"]
    out["coverage"] = sorted(coverage)
    all_coverage = {unit for b in result["delivery_bundles"] for unit in b["coverage"]}
    out["coverage_gaps"] = sorted(all_coverage - coverage)
    out["coverage_scope"] = "matched_subquestions_only"
    out["status"] = "conditional" if checks else "ready"
    out["outcome"] = "missing_evidence" if checks else "applicable_knowledge"
    out["clarifications"] = [copy.deepcopy(c) for c in response["clarifications"] if c["kind"] not in {"required_check", "address"}]
    if out["clarifications"]:
        out["status"], out["outcome"] = "needs_clarification", "semantic_intent_ambiguous"
    if not out["clarification_limit_reached"]:
        for reference in sorted(checks)[:4]:
            prompt = {"kind": "required_check", "check_ref": reference}
            out["clarifications"].append(
                {
                    **prompt,
                    "clarification_id": digest([out["query_id"], reference])[:32],
                    "parent_query_id": out["query_id"],
                    "expected_context_revision": out["context_revision"],
                    "deadline": out["deadline"],
                    "evidence_required_for_environment_predicates": True,
                }
            )
    out["selection_diagnostics"]["material_projection"] = {
        "schema": "whole_body_and_all_checks_v1",
        "complete_source_metadata": "owner_selection_trace",
        "source_material_hash_field": "source_material_sha256",
    }
    out["selection_diagnostics"]["omitted_bundle_count"] = len(result["delivery_bundles"]) - len(roots)
    out["stage_counts"] = {**out.get("stage_counts", {}), "after_budget": len(roots), "selected_materials": len(materials)}
    out["budget"] = {
        **out.get("budget", {}),
        "estimated_tokens": sum(estimate_tokens(m) for m in materials),
        "estimate_type": "projected_material_utf8_bytes_div_4_ceiling",
    }
    # The worker needs guidance and its current validity, not duplicated audit
    # indexes. The versioned wire schema resolves all omitted selector fields
    # through the immutable owner trace, and checks through explicit refs.
    for field in (
        "schema",
        "applicability",
        "missing_facts",
        "missing_capabilities",
        "missing_intent",
        "coverage_gaps",
        "stage_counts",
        "query_hash",
        "score_type",
        "budget",
        "calibrated_probability",
        "delivery_confirmed",
        "application_confirmed",
        "catalog_revision",
        "catalog_source_count",
        "catalog_admitted_count",
        "task_id",
        "request_digest",
        "effective_query_sha256",
        "task_intent_ref",
        "created_at",
    ):
        wire_object(out).pop(field, None)
    out["wire_schema"] = "era-query-response-compact-v1"
    out["selection_diagnostics"] = {
        "trace_event_id": response["selection_diagnostics"]["trace_event_id"],
        "trace_sha256": response["selection_diagnostics"]["trace_sha256"],
        "owner_metadata": "full_selection_and_source_materials",
        "omitted_bundle_count": len(result["delivery_bundles"]) - len(roots),
    }
    omitted = [b["root"] for b in result["delivery_bundles"] if b["root"] not in roots]
    if omitted:
        out["selection_diagnostics"]["omitted_roots"] = omitted
    return out


def _pack_complete_bundles(response: WorkerResponse, result: SelectorProjection, limit: int | None) -> WorkerResponse:
    """Keep any fitting complete closure; never cut a body or its check set."""
    if not result.get("delivery_bundles"):
        return response
    selected = {m["id"] for m in result.get("materials", []) if m.get("role") == "answer"}
    bundles = [b for b in result["delivery_bundles"] if b["root"] in selected]
    if not bundles:
        return response
    if limit is None:
        # FA roots may be complementary despite identical coverage labels.
        # The selector already decided relevance; packing imposes no quota.
        roots = {b["root"] for b in bundles}
        members = {aid for b in bundles for aid in b["members"]}
        coverage = {unit for b in bundles for unit in b["coverage"]}
        return _bundle_projection(response, result, roots, members, coverage)
    roots = set()
    members = set()
    covered: set[str] = set()
    best: WorkerResponse | None = None
    # Establish exact fit before considering any narrower projection.
    all_members = {k for b in bundles for k in b["members"]}
    all_topics = {k for b in bundles for k in b["coverage"]}
    full = _bundle_projection(response, result, selected, all_members, all_topics)
    full["response_size"] = {"limit_tokens": limit, "charged_tokens": 0, "estimate_type": "utf8_json_bytes_div_4_ceiling"}
    if _seal_response(wire_object(full)) <= limit:
        return full
    if len(bundles) <= 8:
        # Final serialization includes shared dependencies, checks and all
        # evidence fields. Never reconsider an instruction rejected upstream.
        winner: tuple[int, int, int, int] | None = None
        for size in range(len(bundles), 0, -1):
            for subset in combinations(bundles, size):
                topics = {unit for b in subset for unit in b["coverage"]}
                if winner and len(topics) < winner[0]:
                    continue
                ids = {k for b in subset for k in b["members"]}
                subset_roots = {b["root"] for b in subset}
                choice = _bundle_projection(response, result, subset_roots, ids, topics)
                choice["response_size"] = {"limit_tokens": limit, "charged_tokens": 0, "estimate_type": "utf8_json_bytes_div_4_ceiling"}
                amount = _seal_response(wire_object(choice))
                minimum = 1 if choice["status"] == "needs_clarification" or choice["required_checks"] and not choice["clarification_limit_reached"] else 0
                while amount > limit and len(choice["clarifications"]) > minimum:
                    choice["clarifications"].pop()
                    amount = _seal_response(wire_object(choice))
                rank = (len(topics), -len(choice["required_checks"]), size, -amount)
                if amount <= limit and (winner is None or rank > winner):
                    best, winner = choice, rank
        if best is not None:
            return best
    pending = list(bundles)
    explicit = result.get("selection_mode") == "fa_semantic"
    costs = {aid: len(result["candidate_materials"][aid]["body"].encode("utf-8")) for aid in result["candidate_materials"]}
    while pending:
        pending.sort(
            key=lambda b: (
                -len(set(b["coverage"]) - covered),
                any(result["candidate_materials"][aid]["applicability"] != "TRUE" for aid in b["members"]),
                sum(costs[aid] for aid in b["members"] if aid not in members),
                b["root"],
            )
        )
        bundle = pending.pop(0)
        if not explicit and not set(bundle["coverage"]) - covered:
            continue
        proposed_roots = roots | {bundle["root"]}
        proposed_members = members | set(bundle["members"])
        material_limit = result.get("budget", {}).get("max_materials", 16)
        if material_limit is not None and len(proposed_members) > material_limit:
            continue
        proposed_coverage = covered | set(bundle["coverage"])
        trial = _bundle_projection(response, result, proposed_roots, proposed_members, proposed_coverage)
        trial["response_size"] = {"limit_tokens": limit, "charged_tokens": 0, "estimate_type": "utf8_json_bytes_div_4_ceiling"}
        tokens = _seal_response(wire_object(trial))
        # Retain at least one explicit clarification for a conditional bundle
        # when rounds remain; its check_ref resolves to the complete check text.
        minimum = 1 if trial["status"] == "needs_clarification" or trial["required_checks"] and not trial["clarification_limit_reached"] else 0
        while tokens > limit and len(trial["clarifications"]) > minimum:
            trial["clarifications"].pop()
            tokens = _seal_response(wire_object(trial))
        if tokens <= limit:
            roots, members, covered, best = proposed_roots, proposed_members, proposed_coverage, trial
    if best is not None:
        return best
    # Preserve the established all-or-none abstention path when no complete
    # instructional bundle fits; the full candidates remain in the owner trace.
    _abstain_for_budget(response)
    response["selection_diagnostics"]["bundle_omission"] = {
        "reason": "no_complete_material_and_check_bundle_fits",
        "candidate_bundles": len(result["delivery_bundles"]),
    }
    response["selection_diagnostics"]["omitted_roots"] = [b["root"] for b in result["delivery_bundles"]]
    response["selection_diagnostics"]["omitted_bundle_count"] = len(result["delivery_bundles"])
    response["stage_counts"] = {**response.get("stage_counts", {}), "after_budget": 0, "selected_materials": 0}
    return response


@dataclass(frozen=True)
class PreparedResponse:
    response: WorkerResponse
    response_json: str
    tokens: int
    trace: dict
    event: dict
    retrieval_counts: dict[str, int | None]


def build_response(namespace: str, task: QueryTask, prepared: PreparedQuery, result: dict, *, external: bool) -> PreparedResponse:
    """Derive hashes, disclosure, complete bundles and exact costs from a single task snapshot."""
    payload = prepared["request"]
    session_id, task_key, request_id = payload["session_id"], payload["task_key"], payload["request_id"]
    question, context_revision, deadline = payload["question"], payload["context_revision"], payload["deadline"]
    parent_query_id, worker_claims = payload["parent_query_id"], payload["worker_claims"]
    request_digest, query_id = prepared["request_digest"], prepared["query_id"]
    rounds, root_query_id, now = prepared["rounds"], prepared["root_query_id"], prepared["now"]
    limit = prepared["limit"]
    context = prepared["context"]
    if not isinstance(result, dict) or not isinstance(result.get("materials", []), list):
        raise ValueError("invalid_query_backend_response")
    if cleaned(result) != result:
        raise ValueError("query_catalog_contains_unredacted_credentials")
    trace_id = query_id + ":diagnostics"
    selection_trace = {"schema": "era-query-selection-trace-v1", "query_id": query_id, "request_digest": request_digest, "selection": copy.deepcopy(result)}
    diagnostics = _selection_diagnostics(result, trace_id, digest(selection_trace))
    worker_result = {key: copy.deepcopy(value) for key, value in result.items() if key not in OWNER_SELECTION_FIELDS}
    validity = [deadline] + [e["expires_at"] for e in task["evidence"].values()]
    if result.get("catalog_valid_until") is not None:
        validity.append(_number(result["catalog_valid_until"], "catalog_valid_until"))
    valid_until = min(validity)
    if time.time() >= valid_until:
        raise ValueError("query_source_expired_during_selection")
    retrieval_counts = _retrieval_counts(result, external=external)
    counts = {**retrieval_counts, "logical_queries": 1, "clarification_continuations": int(bool(parent_query_id)), "automatic_refreshes": 0}
    manifest = [
        {"id": m["id"], "version": m["version"], "body_sha256": hashlib.sha256(m["body"].encode()).hexdigest(), "material_sha256": digest(m)}
        for m in result.get("materials", [])
    ]
    checks = result.get("required_checks", [])
    semantic = result.get("semantic_clarifications", [])
    if not isinstance(semantic, list) or any(
        not isinstance(c, dict)
        or c.get("kind") != "semantic_intent"
        or not isinstance(c.get("prompt"), str)
        or not c["prompt"].strip()
        or ("options" in c and (not isinstance(c["options"], list) or any(not isinstance(option, str) for option in c["options"])))
        for c in semantic
    ):
        raise ValueError("invalid_query_backend_clarifications")
    prompts = [{k: copy.deepcopy(c[k]) for k in ("kind", "prompt", "options") if k in c} for c in semantic]
    prompts += [{"kind": "required_check", "check": c} for c in checks[:4]]
    if not prompts and result.get("outcome") in {"ambiguous", "ambiguous_address", "unresolved", "unresolved_address"}:
        prompts = [
            {
                "kind": "address",
                "prompt": "Specify the intended goal, relation and distinguishing task constraints.",
                "options": result.get("address_options", [])[:4],
            }
        ]
    clarifications = []
    if rounds < task["limits"]["max_clarification_rounds"]:
        for n, prompt in enumerate(prompts):
            clarifications.append(
                {
                    **prompt,
                    "clarification_id": digest([query_id, n, prompt])[:32],
                    "parent_query_id": query_id,
                    "expected_context_revision": context_revision,
                    "deadline": deadline,
                    "evidence_required_for_environment_predicates": True,
                }
            )
    response = {
        **worker_result,
        "selection_diagnostics": diagnostics,
        "protocol_version": payload["protocol_version"],
        "namespace": namespace,
        "session_id": session_id,
        "task_key": task_key,
        "task_id": task["task_id"],
        "query_id": query_id,
        "request_id": request_id,
        "request_digest": request_digest,
        "question_sha256": prepared.get("original_question_sha256", digest(question)),
        "effective_query_sha256": digest(cleaned(question)),
        "query_provenance": "worker_explicit_question",
        "task_intent_ref": task["intent_sha256"],
        "context_revision": context_revision,
        "environment_revision": task["environment_revision"],
        "deadline": deadline,
        "valid_until": valid_until,
        "created_at": now,
        "parent_query_id": parent_query_id,
        "root_query_id": root_query_id or query_id,
        "clarification_round": rounds,
        "clarifications": clarifications,
        "clarification_limit_reached": bool(prompts and not clarifications),
        "worker_claims_verified": False,
        "host_observation_refs": context["evidence_refs"],
        "material_manifest": manifest,
        "replay_requires_current_delivery_validation": True,
        "counts": counts,
        "response_budget_mode": "legacy_bounded" if prepared["bounded"] else "unbounded",
        "response_budget_hint": payload["response_budget"],
        "evidence_level": "prepared_response_only",
        "task_success_effect": None,
    }
    if response.get("status") == "abstain" and clarifications:
        response["status"] = "needs_clarification"
    if semantic and clarifications and response.get("outcome") != "independent_readings_disagree":
        response["status"], response["outcome"] = "needs_clarification", "semantic_intent_ambiguous"
    if response["clarification_limit_reached"] and response.get("status") == "needs_clarification":
        # A final disagreement is an abstention with its original reason.
        # No prompt can be answered, so byte fitting must not reserve one.
        response["status"] = "abstain"
    # Owner selection can supply extra fields. The packer only consumes the wire fields it owns.
    packed = _pack_complete_bundles(cast(WorkerResponse, response), cast(SelectorProjection, result), limit)
    response_tokens = _fit_response(packed, limit)
    event = {
        "query_id": query_id,
        "request_digest": request_digest,
        "question_sha256": packed["question_sha256"],
        "context_revision": context_revision,
        "response_sha256": packed["response_sha256"],
        "material_manifest": packed["material_manifest"],
        "status": packed.get("status"),
        "outcome": packed.get("outcome"),
        "counts": counts,
        "response_tokens": response_tokens,
        "selection_trace_event_id": trace_id,
        "selection_trace_sha256": diagnostics["trace_sha256"],
        "parent_query_id": parent_query_id,
        "worker_claims_sha256": prepared.get("original_worker_claims_sha256", digest(worker_claims)),
        "worker_claims_verified": False,
    }
    return PreparedResponse(packed, canonical(wire_object(packed)), response_tokens, selection_trace, event, retrieval_counts)
