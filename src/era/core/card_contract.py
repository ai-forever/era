"""Pure, versioned review contracts for the opt-in query protocol.

Nothing here reads or writes a store. A review is an owner-authored statement,
not an automatic extraction of semantics or a verification of runtime facts.
"""

from __future__ import annotations

import copy
import json
import math
from typing import Never
from ..foundation.runtime_io import canonical as canonical_json, digest, is_sha256
from ..foundation.semantic_protocol import is_declared_number
from . import instance_rules, lesson_results

POLICY_REVISION = "era-query-selector-v2.3"
READABLE = frozenset({"accepted", "verified", "proven", "canon", "верифицированный", "апробированный", "канон", "меньшинство"})
SCHEMA = "era-query-card-v2"
RELEVANCE_POLICY = "reviewed-anchors-v1"
CATEGORIES = frozenset({"environment_capability", "environment_static", "task_intent", "dynamic_state", "applicability", "procedural_step", "postcondition"})
NON_GATING = frozenset({"procedural_step", "postcondition"})
OPS = frozenset({"eq", "ne", "in", "gte", "lte", "exists"})


def compare_instances(graph: dict, rule: dict, *, target: str | None = None) -> dict:
    """Run a versioned comparison without changing the existing card contract or the issued slice."""
    return instance_rules.compare(graph, rule, target=target)


def label(value: object) -> str:
    """Normalize whitespace and case in a nonempty bounded label."""
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise ValueError("invalid_contract_label")
    return " ".join(value.casefold().split())


def primitive(value: object) -> bool:
    """Return whether a value is a supported scalar for an applicability predicate."""
    return value is None or type(value) in (str, bool, int) or type(value) is float and math.isfinite(value)


def predicate(value: dict) -> dict:
    """Validate a card predicate and normalize its fact, operator and comparison value."""
    if not isinstance(value, dict) or value.get("op") not in OPS:
        raise ValueError("invalid_contract_predicate")
    out = {"fact": label(value.get("fact")), "op": value["op"]}
    wanted = value.get("value", True if value["op"] == "exists" else None)
    if value["op"] == "exists":
        if wanted is not True:
            raise ValueError("invalid_exists_predicate")
    elif value["op"] == "in":
        if not isinstance(wanted, list) or not wanted or len(wanted) > 64 or any(v is None or not primitive(v) for v in wanted):
            raise ValueError("invalid_in_predicate")
    elif wanted is None or not primitive(wanted) or (value["op"] in {"gte", "lte"} and type(wanted) not in (int, float)):
        raise ValueError("invalid_predicate_value")
    out["value"] = copy.deepcopy(wanted)
    return out


def _finite_number(value: object) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def predicate_result(condition: dict, values: dict) -> bool | None:
    """Evaluate an already validated predicate under the shared SDK and terminal type policy."""
    got = values.get(condition["fact"])
    if got is None:
        return None
    op, want = condition["op"], condition["value"]
    numeric = is_declared_number(condition["fact"])
    if numeric:
        # Never let a malformed number establish a negative condition. Python
        # compares int with float exactly, without casting large ints to float.
        if not _finite_number(got):
            return None
        if op != "exists" and not all(_finite_number(v) for v in (want if op == "in" else [want])):
            return None
    if op == "exists":
        return True
    if op in {"eq", "ne"}:
        equal = (numeric or type(got) is type(want)) and got == want
        return equal if op == "eq" else not equal
    if op == "in":
        return any((numeric or type(got) is type(x)) and got == x for x in want)
    if not _finite_number(got):
        return None
    return got >= want if op == "gte" else got <= want


def evaluate(condition: dict, values: dict) -> str:
    """Return TRUE/FALSE/UNKNOWN, applying numeric equivalence only to declared numbers."""
    ok = predicate_result(predicate(condition), values)
    return "UNKNOWN" if ok is None else "TRUE" if ok else "FALSE"


def object_field(card: dict, key: str, default: dict | list | str | int | float | bool | None) -> dict | list | str | int | float | bool | None:
    """Read a card field, decoding stored JSON text or copying an already-decoded value."""
    value = card.get(key, default)
    return json.loads(value) if isinstance(value, str) else copy.deepcopy(value)


def beacon_of(card: dict) -> dict:
    """Read the card’s beacon object from its current or legacy storage field."""
    value = object_field(card, "beacon", None)
    if value is None:
        value = object_field(card, "beacon_json", {})
    if not isinstance(value, dict):
        raise ValueError("invalid_beacon_metadata")
    return value


def legacy_conditions(card: dict) -> list[dict]:
    """Preserve every legacy formal requirement; absence of evidence is UNKNOWN."""
    meta = beacon_of(card)
    pre = meta.get("pre", [])
    if not isinstance(pre, list) or len(pre) > 64:
        raise ValueError("invalid_legacy_pre")
    result = []
    for index, raw in enumerate(pre):
        result.append(
            {
                "id": "legacy-pre-" + str(index),
                "category": "applicability",
                **predicate(raw),
                "legacy_ref": {"source": "beacon.pre", "index": index},
                "check": "Verify the required observation before applying this guidance.",
            }
        )
    post = meta.get("post", [])
    if not isinstance(post, list) or len(post) > 64:
        raise ValueError("invalid_legacy_post")
    for index, raw in enumerate(post):
        result.append(
            {
                "id": "legacy-post-" + str(index),
                "category": "postcondition",
                **predicate(raw),
                "legacy_ref": {"source": "beacon.post", "index": index},
                "check": "Verify this outcome after applying the procedure.",
            }
        )
    runtime = object_field(card, "pre_json", [])
    if not isinstance(runtime, list) or len(runtime) > 64:
        raise ValueError("invalid_runtime_pre")
    for index, raw in enumerate(runtime):
        if not isinstance(raw, dict) or not raw or set(raw) - {"tool", "env"}:
            raise ValueError("invalid_runtime_pre")
        for key, wanted in sorted(raw.items()):
            name = label(wanted)
            result.append(
                {
                    "id": "runtime-" + str(index) + "-" + key,
                    "category": "environment_capability" if key == "tool" else "environment_static",
                    "fact": name if key == "tool" else "env",
                    "op": "eq",
                    **({"runtime_tool": wanted} if key == "tool" else {}),
                    "value": True if key == "tool" else wanted,
                    "check": "Obtain host-attested runtime evidence.",
                }
            )
    runtime_requires = card.get("runtime_requires", [])
    if not isinstance(runtime_requires, list) or len(runtime_requires) > 64:
        raise ValueError("invalid_runtime_requires")
    for name in runtime_requires:
        result.append(
            {
                "id": "capability-" + label(name),
                "category": "environment_capability",
                "fact": label(name),
                "op": "eq",
                "value": True,
                "check": "Obtain host-attested capability evidence.",
            }
        )
    return result


def _relevance(raw: object) -> dict:
    if not isinstance(raw, dict) or set(raw) != {"policy", "anchors", "coverage_terms"} or (raw["policy"] != RELEVANCE_POLICY):
        raise ValueError("invalid_relevance_contract")
    anchors, coverage = raw["anchors"], raw["coverage_terms"]
    if not isinstance(anchors, list) or len(anchors) > 64 or not isinstance(coverage, dict) or len(coverage) > 64:
        raise ValueError("invalid_relevance_contract")
    coverage_terms: dict[str, list[str]] = {}
    out = {"policy": RELEVANCE_POLICY, "anchors": sorted({label(x) for x in anchors}), "coverage_terms": coverage_terms}
    for key, terms in sorted(coverage.items()):
        if not isinstance(terms, list) or not terms or len(terms) > 64:
            raise ValueError("invalid_coverage_terms")
        previous = coverage_terms.get(label(key), [])
        coverage_terms[label(key)] = sorted(set(previous) | {label(x) for x in terms})
    return out


def validate_card_contract(card: dict) -> dict:
    """Validate review metadata and return effective categorized conditions.

    Empty formal preconditions are permitted. Nonempty free-form prerequisites
    with no formal gate require explicit owner review; this is a review flag,
    never guessed predicates. Legacy predicates may be reclassified only via a
    matching legacy_ref in a reviewed new version.
    """
    if not isinstance(card, dict):
        raise ValueError("invalid_card")
    legacy = legacy_conditions(card)
    raw = object_field(card, "query_contract", None)
    warnings = []
    if raw is None:
        if str(card.get("preconditions") or "").strip() and not legacy:
            warnings.append("freeform_without_formal_preconditions")
        return {
            "schema": SCHEMA,
            "reviewed": False,
            "conditions": legacy,
            "relevance": None,
            "review_required": bool(warnings),
            "warnings": warnings,
            "contract": None,
        }
    if not isinstance(raw, dict) or set(raw) != {"schema", "review", "conditions", "relevance", "source"} or raw.get("schema") != SCHEMA:
        raise ValueError("invalid_query_card_contract")
    review, source = raw["review"], raw["source"]
    if (
        not isinstance(review, dict)
        or set(review) != {"status", "reviewer", "rationale", "freeform_disposition"}
        or (review.get("status") != "reviewed" or review.get("freeform_disposition") not in {"formalized", "general_no_prerequisites"})
    ):
        raise ValueError("unreviewed_card_contract")
    label(review["reviewer"])
    label(review["rationale"])
    if (
        not isinstance(source, dict)
        or set(source) != {"id", "version", "sha256"}
        or (
            source.get("id") != card.get("id")
            or type(source.get("version")) is not int
            or type(card.get("version")) is not int
            or not 0 < source["version"] < card["version"]
            or not is_sha256(source.get("sha256"))
        )
    ):
        raise ValueError("invalid_review_source")
    rows = raw["conditions"]
    if not isinstance(rows, list) or len(rows) > 128:
        raise ValueError("invalid_review_conditions")
    conditions, ids, replaced = [], set(), set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"id", "category", "fact", "op", "value", "check", "legacy_ref"} or (row.get("category") not in CATEGORIES):
            raise ValueError("invalid_condition_category")
        identity = label(row.get("id"))
        if identity in ids:
            raise ValueError("duplicate_condition_id")
        ids.add(identity)
        check = row.get("check")
        if not isinstance(check, str) or not check.strip() or len(check) > 500:
            raise ValueError("invalid_contract_label")
        condition = {"id": identity, "category": row["category"], **predicate(row), "check": check}
        if row["category"] == "environment_capability" and (condition["op"] != "eq" or type(condition["value"]) is not bool):
            raise ValueError("capability_condition_requires_boolean")
        if "legacy_ref" in row:
            ref = row["legacy_ref"]
            if (
                not isinstance(ref, dict)
                or set(ref) != {"source", "index"}
                or ref["source"] not in {"beacon.pre", "beacon.post"}
                or type(ref["index"]) is not int
            ):
                raise ValueError("invalid_legacy_condition_reference")
            key = (ref["source"], ref["index"])
            prior = next((x for x in legacy if x.get("legacy_ref") == ref), None)
            if prior is None or canonical_json(predicate(prior)) != canonical_json(predicate(condition)) or key in replaced:
                raise ValueError("legacy_condition_changed_without_source_review")
            # A legacy environment/applicability observation cannot be moved
            # into the worker-asserted intent namespace to manufacture truth.
            if ref["source"] == "beacon.post" and row["category"] != "postcondition":
                raise ValueError("legacy_postcondition_category_changed")
            if row["category"] == "task_intent":
                raise ValueError("legacy_fact_cannot_become_worker_intent")
            replaced.add(key)
            condition["legacy_ref"] = copy.deepcopy(ref)
        conditions.append(condition)
    reviewed_posts = {canonical_json(predicate(x)) for x in conditions if x["category"] == "postcondition"}
    for old in legacy:
        ref = old.get("legacy_ref", {})
        if (ref.get("source"), ref.get("index")) in replaced:
            continue
        if old["category"] == "postcondition" and canonical_json(predicate(old)) in reviewed_posts:
            continue
        conditions.append(old)
    if len({c["id"] for c in conditions}) != len(conditions):
        raise ValueError("duplicate_condition_id")
    if (
        str(card.get("preconditions") or "").strip()
        and review["freeform_disposition"] == "formalized"
        and not any(condition["category"] not in NON_GATING for condition in conditions)
    ):
        raise ValueError("freeform_formalized_without_classified_conditions")
    environment_names = {x["fact"] for x in conditions if x["category"] not in NON_GATING | {"task_intent"}}
    if any(x["category"] == "task_intent" and x["fact"] in environment_names for x in conditions):
        raise ValueError("intent_and_environment_predicate_collision")
    if review["freeform_disposition"] == "general_no_prerequisites" and any(x["category"] not in NON_GATING for x in conditions):
        raise ValueError("general_card_has_gating_conditions")
    normalized = {**copy.deepcopy(raw), "conditions": copy.deepcopy(rows), "relevance": _relevance(raw["relevance"])}
    return {
        "schema": SCHEMA,
        "reviewed": True,
        "conditions": conditions,
        "relevance": normalized["relevance"],
        "review_required": False,
        "warnings": warnings,
        "contract": normalized,
    }


def create_reviewed_version(
    card: dict, *, conditions: list[dict], relevance: dict, reviewer: str, rationale: str, freeform_disposition: str = "formalized"
) -> dict:
    """Return a new version object. Never modify a source object."""
    if not isinstance(card, dict) or type(card.get("version")) is not int or card["version"] < 1:
        raise ValueError("source_card_requires_version")
    label(card.get("id"))
    out = copy.deepcopy(card)
    out["version"] += 1
    out["query_contract"] = {
        "schema": SCHEMA,
        "review": {"status": "reviewed", "reviewer": reviewer, "rationale": rationale, "freeform_disposition": freeform_disposition},
        "conditions": copy.deepcopy(conditions),
        "relevance": copy.deepcopy(relevance),
        "source": {"id": card["id"], "version": card["version"], "sha256": digest(card)},
    }
    validate_card_contract(out)
    return out


def validate_query_catalog(catalog: dict, *, now: float, namespace: str | None = None) -> dict:
    """Validate an owner-installed catalog at an explicit time, without I/O.

    Integrity/admission errors reject the catalog. A valid immutable card that
    has expired (or is not valid yet) is excluded with an explicit diagnostic.
    Hashes bind content; the host's owner-controlled publication boundary is
    what establishes authority. A self-authored worker file is not admission.
    """
    policies = {"selector": POLICY_REVISION, "card_contract": SCHEMA, "relevance": RELEVANCE_POLICY, "admission": "era-query-catalog-admission-v1"}

    def fail(reason: str) -> Never:
        raise ValueError("invalid_query_catalog:" + reason)

    def timestamp(value: object) -> bool:
        return (type(value) is int or type(value) is float) and math.isfinite(value)

    def sha(value: object) -> bool:
        return is_sha256(value)

    if not timestamp(now):
        fail("invalid_current_time")
    if not isinstance(catalog, dict) or catalog.get("schema") != "era-query-catalog-v2":
        fail("schema")
    strict = "lesson_results_sha256" in catalog
    batch_hash = catalog.get("lesson_results_sha256")
    if strict:
        policies["admission"] = lesson_results.VERIFIED_ADMISSION
        if not is_sha256(batch_hash) and (batch_hash is not None or catalog.get("cards")):
            fail("lesson_results_pin")
    if catalog.get("policy_versions") != policies:
        fail("unsupported_policy_versions")
    if "namespace" in catalog and (not isinstance(catalog["namespace"], str) or not catalog["namespace"].strip() or catalog["namespace"] != namespace):
        fail("namespace_mismatch")
    for key in ("revision", "reviewer"):
        if not isinstance(catalog.get(key), str) or not catalog[key].strip():
            fail(key)
    if not timestamp(catalog.get("built_as_of")) or catalog["built_as_of"] > now:
        fail("invalid_build_time")
    source = catalog.get("source")
    if (
        not isinstance(source, dict)
        or not isinstance(source.get("snapshot_id"), str)
        or not source["snapshot_id"].strip()
        or not sha(source.get("sha256"))
        or not sha(catalog.get("review_manifest_sha256"))
    ):
        fail("source_pins")
    cards, held = catalog.get("cards"), catalog.get("held_for_review")
    if not isinstance(cards, list) or not isinstance(held, list) or len(cards) + len(held) > 8192:
        fail("cards")
    eligible, source_eligible = catalog.get("eligible_versions"), catalog.get("source_eligible_versions")
    if not isinstance(eligible, dict) or not isinstance(source_eligible, dict):
        fail("eligible_versions")
    for versions in (eligible, source_eligible):
        if any(not isinstance(key, str) or not key.strip() or type(value) is not int or value < 1 for key, value in versions.items()):
            fail("eligible_version_value")
    expected_counts = {"source": len(cards) + len(held), "admitted_new_versions": len(cards), "held_for_review": len(held)}
    if catalog.get("counts") != expected_counts or any(type(v) is not int for v in catalog["counts"].values()):
        fail("counts")
    if catalog.get("all_source_cards_migrated") is not (bool(cards) and not held):
        fail("migration_counts")
    identities, held_ids = set(), set()
    for row in held:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("id"), str)
            or not row["id"].strip()
            or row["id"] in held_ids
            or type(row.get("version")) is not int
            or row["version"] < 1
            or not sha(row.get("source_sha256"))
            or not isinstance(row.get("reasons"), list)
            or not row["reasons"]
            or any(not isinstance(x, str) or not x for x in row["reasons"])
        ):
            fail("held_entry")
        held_ids.add(row["id"])
    accepted, rejections = [], {}
    for card in cards:
        if not isinstance(card, dict) or not isinstance(card.get("id"), str) or not card["id"].strip() or card["id"] in identities or card["id"] in held_ids:
            fail("duplicate_card_identity")
        aid = card["id"]
        identities.add(aid)
        if type(card.get("version")) is not int or card["version"] < 2 or eligible.get(aid) != card["version"]:
            fail("admitted_version")
        if card.get("retired", False) or card.get("status") not in READABLE:
            fail("unreadable_card")
        if any(
            card.get(flag) is not True
            for flag in ("accepted", "provenance_valid", "rights_valid", "cohort_valid", "source_valid", "validity_valid", "eligible")
        ):
            fail("admission_flags")
        validate_delivery_card(card)
        contract = validate_card_contract(card)
        if not contract["reviewed"]:
            fail("unreviewed_contract")
        reviewed = contract["contract"]
        if reviewed["review"]["reviewer"] != catalog["reviewer"]:
            fail("reviewer_mismatch")
        pin = reviewed["source"]
        if pin["version"] + 1 != card["version"] or source_eligible.get(aid) != pin["version"]:
            fail("source_version")
        admission = card.get("catalog_admission")
        if (
            not isinstance(admission, dict)
            or admission.get("schema") != policies["admission"]
            or not timestamp(admission.get("reviewed_at"))
            or admission["reviewed_at"] != catalog["built_as_of"]
            or admission.get("source_snapshot") != source["snapshot_id"]
            or admission.get("source_file_sha256") != source["sha256"]
            or admission.get("source_card_sha256") != pin["sha256"]
            or admission.get("review_manifest_sha256") != catalog["review_manifest_sha256"]
            or type(admission.get("eligible_source_version")) is not int
            or admission["eligible_source_version"] != pin["version"]
        ):
            fail("admission_source_pins")
        if admission.get("admitted_card_sha256") != digest({key: value for key, value in card.items() if key != "catalog_admission"}):
            fail("admitted_card_hash")
        if strict:
            proof = admission.get("lesson_receipt")
            if (
                not isinstance(proof, dict)
                or not is_sha256(proof.get("result_sha256"))
                or not isinstance(batch_hash, str)
                or proof != lesson_results.receipt(catalog["review_manifest_sha256"], batch_hash, pin["sha256"], proof["result_sha256"])
            ):
                fail("lesson_result_binding")
        elif "lesson_receipt" in admission:
            fail("lesson_result_policy_missing")
        evidence = admission.get("evidence")
        if not isinstance(evidence, dict) or evidence.get("accepted") is not True:
            fail("acceptance_evidence")
        for category in ("provenance", "rights", "cohort", "validity"):
            proof = evidence.get(category)
            if (
                not isinstance(proof, dict)
                or proof.get("approved") is not True
                or not isinstance(proof.get("evidence_ref"), str)
                or not proof["evidence_ref"].strip()
            ):
                fail(category + "_evidence")
        for key in ("valid_from", "valid_until"):
            if card.get(key) is not None and not timestamp(card[key]):
                fail("invalid_" + key)
        if card.get("valid_from") is not None and card.get("valid_until") is not None and card["valid_from"] >= card["valid_until"]:
            fail("invalid_validity_interval")
        updates = admission.get("dependency_version_review")
        if not isinstance(updates, dict):
            fail("dependency_version_review")
        beacon_dependencies, direct_dependencies = beacon_of(card).get("dependencies", []), card.get("dependencies", [])
        if not isinstance(beacon_dependencies, list) or not isinstance(direct_dependencies, list):
            fail("dependency_metadata")
        dependencies = [*beacon_dependencies, *direct_dependencies]
        for identity, change in updates.items():
            if (
                not isinstance(change, dict)
                or set(change) != {"from", "to", "rationale"}
                or type(change["from"]) is not int
                or type(change["to"]) is not int
                or min(change["from"], change["to"]) < 1
                or not isinstance(change["rationale"], str)
                or not change["rationale"].strip()
            ):
                fail("dependency_version_review")
            matching = [dep for dep in dependencies if isinstance(dep, dict) and dep.get("artifact_id") == identity]
            if not matching or any(dep.get("version") != change["to"] for dep in matching):
                fail("dependency_review_target_pin")
        if card.get("valid_from") is not None and now < card["valid_from"]:
            rejections[aid] = ["source_not_yet_valid"]
        elif card.get("valid_until") is not None and now >= card["valid_until"]:
            rejections[aid] = ["source_expired"]
        else:
            accepted.append(copy.deepcopy(card))
    if set(eligible) != identities or not set(source_eligible) <= identities | held_ids:
        fail("eligible_catalog_identity_mismatch")
    return {"cards": accepted, "rejections": rejections, "source_count": len(cards) + len(held), "admitted_count": len(accepted), "policy_versions": policies}


def _dependencies(card: dict) -> list[dict]:
    raw = list(beacon_of(card).get("dependencies", [])) + list(card.get("dependencies", []))
    result: dict[str, dict] = {}
    for dep in raw:
        if (
            not isinstance(dep, dict)
            or set(dep) - {"artifact_id", "version", "satisfied_by"}
            or (not isinstance(dep.get("artifact_id"), str) or not dep["artifact_id"].strip() or type(dep.get("version")) is not int or dep["version"] < 1)
        ):
            raise ValueError("invalid_query_dependency")
        key = dep["artifact_id"]
        if key in result and result[key] != dep:
            raise ValueError("conflicting_dependency_versions")
        if "satisfied_by" in dep:
            predicate(dep["satisfied_by"])
        result[key] = copy.deepcopy(dep)
    return [result[k] for k in sorted(result)]


def validate_delivery_card(card: dict) -> tuple[list[dict], list[str]]:
    """Validate the material body and return versioned dependencies and conflicting material IDs."""
    if not isinstance(card.get("body"), str):
        raise ValueError("invalid_material_body")
    dependencies = _dependencies(card)
    conflicts = card.get("conflicts", [])
    if not isinstance(conflicts, list) or any(not isinstance(x, str) or not x.strip() for x in conflicts):
        raise ValueError("invalid_query_conflicts")
    return dependencies, conflicts
