"""Owner-only, independently observed procedural steps for terminal inventories.

This adapter never authorizes actions or writes signed practice records. The
owner authenticates and pins the review and the independent execution journal.
A matching operation is not proof of intent or of a causal benefit.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math

from ..core.card_contract import canonical_json, digest, validate_delivery_card, validate_query_catalog
from ..foundation.runtime_io import is_sha256
from .memory_admission import build_catalog


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _labels(value: object, *, unique: bool = False) -> bool:
    return (
        isinstance(value, list)
        and 0 < len(value) <= 256
        and all(isinstance(s, str) and 0 < len(s) <= 500 and s.strip() == s for s in value)
        and (not unique or len(set(value)) == len(value))
    )


def _observation(row: dict, run_id: str, verifier: str) -> None:
    if (
        not isinstance(row, dict)
        or row.get("execution_id") != run_id
        or row.get("verifier") != verifier
        or not is_sha256(row.get("trace_sha256"))
        or not isinstance(row.get("events"), list)
        or not all(isinstance(op, str) and op for op in row["events"])
        or not isinstance(row.get("checks"), dict)
        or not all(isinstance(k, str) and v in ("passed", "failed", "unknown") for k, v in row["checks"].items())
    ):
        raise ValueError("invalid_host_observation")


def _match(step: dict, observation: dict) -> dict:
    """An ordered subsequence may have other operations between its members."""
    indices: list[int] = []
    pos = 0
    events = observation["events"]
    for expected in step["actions"]:
        try:
            pos = events.index(expected, pos)
        except ValueError:
            return {"state": "not_observed", "indices": indices}
        indices.append(pos)
        pos += 1
    verdicts = [observation["checks"].get(key, "unknown") for key in step["checks"]]
    state = "confirmed"
    if "failed" in verdicts:
        state = "postcondition_failed"
    elif "unknown" in verdicts:
        state = "postcondition_unknown"
    return {"state": state, "indices": indices}


def _extract(card: dict, row: dict, obs: dict) -> tuple[list[dict], list[dict]]:
    body = card["body"]
    end = 0
    passed: list[dict] = []
    held: list[dict] = []
    if not isinstance(row.get("steps"), list) or len(row["steps"]) > 128:
        raise ValueError("invalid_steps")
    for step in row["steps"]:
        if not isinstance(step, dict) or set(step) != {"start", "end", "actions", "checks", "standalone"}:
            raise ValueError("invalid_step_fields")
        a, b = step["start"], step["end"]
        if (
            type(a) is not int
            or type(b) is not int
            or not end <= a < b <= len(body)
            or not body[a:b].strip()
            or not _labels(step["actions"])
            or not _labels(step["checks"], unique=True)
        ):
            raise ValueError("invalid_step_evidence")
        end = b
        match = _match(step, obs)
        if step["standalone"] is not True:
            match["state"] = "context_required"
        item = {**copy.deepcopy(step), "text_sha256": _sha(body[a:b].encode()), **match}
        (passed if match["state"] == "confirmed" else held).append(item)
    return passed, held


def build_step_catalog(
    raw: bytes, manifest: dict, *, plan: dict, plan_sha256: str, observations: dict, as_of: float, atomic_steps: bool = False
) -> tuple[dict, dict]:
    """Compile a pinned plan of stand-alone excerpts into a new strict catalog.

    Only independent, unlinked procedure cards are eligible. Complex sources
    need fresh review. The previous manifest, source bytes and facts are never
    changed in place. Return (query catalog, private observation index).
    """
    if type(atomic_steps) is not bool:
        raise ValueError("invalid_atomic_steps")
    base = build_catalog(raw, manifest, as_of=as_of)
    if (
        not isinstance(plan, dict)
        or digest(plan) != plan_sha256
        or plan.get("schema") != "era-step-plan-v1"
        or plan.get("source_sha256") != _sha(raw)
        or plan.get("manifest_sha256") != digest(manifest)
        or not isinstance(plan.get("reviews"), dict)
        or not _labels([plan.get("verifier")])
        or plan["verifier"].casefold() == manifest["reviewer"].casefold()
        or not isinstance(observations, dict)
    ):
        raise ValueError("unbound_step_plan")
    source = json.loads(raw.decode("utf-8-sig"))
    originals = {c["id"]: c for c in source["cards"]}
    eligible = {c["id"] for c in validate_query_catalog(base, now=as_of)["cards"]}
    if not plan["reviews"].keys() <= originals.keys():
        raise ValueError("unknown_step_source")
    priors = {r["id"]: r for r in manifest["reviews"]}
    token = digest(["era-step-atomic-v1" if atomic_steps else "era-step-projection-v1", plan_sha256])
    export: dict = {"schema": source["schema"], "snapshot_id": "steps-" + token, "cards": []}
    review = {**copy.deepcopy(manifest), "revision": "steps-" + token, "eligible_versions": {}, "reviews": []}
    results: dict = {"schema": "era-lesson-results-v1", "verifier": plan["verifier"], "results": []}
    index: dict = {"schema": "era-step-index-v1", "plan_sha256": plan_sha256, "materials": {}, "held": {}}
    for key, card in originals.items():
        row = plan["reviews"].get(key)
        if key not in eligible or not isinstance(row, dict) or row.get("approved") is not True:
            index["held"][key] = "source_or_projection_not_approved"
            continue
        if row.get("source_sha256") != digest(card) or card.get("kind") != "skill":
            raise ValueError("invalid_step_source")
        # No transitive authorizations or free-form embedded policy may be
        # inherited by a shortened procedure.
        if any(validate_delivery_card(card)) or set(card) - {
            "id",
            "kind",
            "status",
            "version",
            "title",
            "body",
            "accepted",
            "author_id",
            "source_task",
            "valid_from",
            "valid_until",
        }:
            index["held"][key] = "requires_full_source_review"
            continue
        run_id = row.get("execution_id")
        if not isinstance(run_id, str) or not _labels([run_id]):
            raise ValueError("invalid_source_execution")
        obs = observations.get(run_id)
        if obs is None:
            index["held"][key] = "no_observation"
            continue
        _observation(obs, run_id, plan["verifier"])
        if row.get("observation_sha256") != digest(obs) or obs.get("source_sha256") != digest(card):
            raise ValueError("unbound_training_observation")
        passed, held = _extract(card, row, obs)
        if held or not passed:
            index["held"][key] = held or "no_reviewed_steps"
        if not passed:
            continue
        # Atomic mode preserves exact reviewed spans and provenance. Identical
        # excerpts with the same checks/actions cannot inflate proposal counts.
        groups = [passed]
        if atomic_steps:
            groups, seen = [], set()
            for item in passed:
                signature = digest([item["text_sha256"], item["actions"], sorted(item["checks"])])
                if signature not in seen:
                    groups.append([item])
                    seen.add(signature)
        for group in groups:
            text = "\n".join(card["body"][s["start"] : s["end"]] for s in group)
            identity = "step-" + digest([digest(card), group, digest(obs)])
            derived = {**copy.deepcopy(card), "id": identity, "body": text, "version": 1}
            checks = sorted({c for s in group for c in s["checks"]})
            binding = {"task_id": run_id, "trace_sha256": obs["trace_sha256"]}
            check = {"lesson_check": {**binding, "check_ids": checks}}
            reviewed = {**copy.deepcopy(priors[key]), "id": identity, "source_version": 1, "source_sha256": digest(derived), **check}
            review["reviews"].append(reviewed)
            review["eligible_versions"][identity] = 1
            export["cards"].append(derived)
            results["results"].append(
                {
                    "id": identity,
                    "source_version": 1,
                    "source_sha256": digest(derived),
                    **binding,
                    "scope": "lesson",
                    "checks": [{"id": name, "verdict": obs["checks"][name]} for name in checks],
                }
            )
            index["materials"][identity] = {
                "source_id": key,
                "source_sha256": digest(card),
                "training_trace": obs["trace_sha256"],
                "body_sha256": _sha(text.encode()),
                "version": 2,
                "steps": group,
            }
    projected = canonical_json(export).encode()
    review["source_sha256"] = results["source_sha256"] = _sha(projected)
    review["lesson_results_sha256"] = digest(results)
    catalog = build_catalog(projected, review, as_of=as_of, require_verified_lessons=True, lesson_results=results)
    admitted = {card["id"] for card in validate_query_catalog(catalog, now=as_of)["cards"]}
    for identity in list(index["materials"]):
        if identity not in admitted:
            info = index["materials"].pop(identity)
            index["held"][info["source_id"]] = "strict_admission_failed"
    index["catalog_sha256"] = digest(catalog)
    return catalog, index


def bind_step_request(response: dict, index: dict, *, index_sha256: str, execution_id: str, worker_input: str, delivered: list[dict], now: float) -> dict:
    """Host records the actual outgoing input. This never signs an application."""
    if (
        digest(index) != index_sha256
        or index.get("schema") != "era-step-index-v1"
        or not _labels([execution_id])
        or not isinstance(worker_input, str)
        or not worker_input.strip()
        or type(now) not in (int, float)
        or not math.isfinite(now)
        or not now < min(response["valid_until"], response["deadline"])
        or response["response_sha256"] != digest({k: v for k, v in response.items() if k != "response_sha256"})
        or response.get("catalog_sha256") != index["catalog_sha256"]
    ):
        raise ValueError("step_request_binding_failure")
    material_ids = []
    expected = []
    for m in response["materials"]:
        if m["diagnostic_only"] or m["applicability"] != "TRUE":
            raise ValueError("ineligible_step_material")
        record = index["materials"].get(m["id"])
        if (
            not record
            or m["id"] in material_ids
            or record["version"] != m["version"]
            or record["body_sha256"] != m["body_sha256"]
            or _sha(m["body"].encode()) != m["body_sha256"]
        ):
            raise ValueError("step_material_mismatch")
        material_ids.append(m["id"])
        expected.append({"id": m["id"], "text": m["body"]})
    if delivered != expected or (delivered and response["status"] != "ready"):
        raise ValueError("unmatched_step_input")
    pos = 0
    for item in expected:
        start = worker_input.find(item["text"], pos)
        if start < 0:
            raise ValueError("missing_step_input")
        pos = start + len(item["text"])
    return {
        "schema": "era-step-request-v1",
        "execution_id": execution_id,
        "query_id": response["query_id"],
        "response_sha256": response["response_sha256"],
        "index_sha256": index_sha256,
        "worker_input_sha256": _sha(worker_input.encode()),
        "materials": material_ids,
        "observed_at": now,
    }


def assess_step_use(binding: dict, index: dict, observation: dict, *, binding_sha256: str, observation_sha256: str, verifier: str) -> dict:
    """Compare independent observations with delivered step plans, without assigning causal credit."""
    if (
        digest(binding) != binding_sha256
        or binding.get("schema") != "era-step-request-v1"
        or digest(observation) != observation_sha256
        or digest(index) != binding["index_sha256"]
        or observation.get("binding_sha256") != binding_sha256
        or observation.get("worker_input_sha256") != binding["worker_input_sha256"]
    ):
        raise ValueError("unbound_step_observation")
    if not _labels([verifier]):
        raise ValueError("invalid_host_verifier")
    _observation(observation, binding["execution_id"], verifier)
    groups: dict = {}
    for identity in binding["materials"]:
        if observation["trace_sha256"] == index["materials"][identity]["training_trace"]:
            raise ValueError("training_trace_cannot_prove_transfer")
        for step in index["materials"][identity]["steps"]:
            key = digest([step["actions"], sorted(step["checks"])])
            if key not in groups:
                groups[key] = {**_match(step, observation), "candidates": []}
            groups[key]["candidates"].append({"material": identity, "text_sha256": step["text_sha256"]})
    return {
        "schema": "era-step-observation-v1",
        "binding_sha256": binding_sha256,
        "observation_sha256": observation_sha256,
        "trace_sha256": observation["trace_sha256"],
        "groups": groups,
        "causal_attribution": "not_established",
        "authorizes_action": False,
    }
