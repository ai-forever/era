"""Prepare query memory from a pinned JSON export and explicit owner review.

Offline only. Never opens a database or edits a source card. All admission
decisions come from explicit owner-reviewed evidence, not inferred text.
"""

from __future__ import annotations

import copy
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

sys.dont_write_bytecode = True

from ..core import lesson_results as lesson_policy
from ..foundation.runtime_io import is_sha256
from ..core.card_contract import RELEVANCE_POLICY, SCHEMA, beacon_of, create_reviewed_version, digest, label
from era.retrieval.query_selection import POLICY_REVISION, READABLE  # noqa: E402

MANIFEST_SCHEMA = "era-query-card-review-manifest-v2"
CATALOG_SCHEMA = "era-query-catalog-v2"
ADMISSION_SCHEMA = "era-query-catalog-admission-v1"
POLICY_VERSIONS = {"selector": POLICY_REVISION, "card_contract": SCHEMA, "relevance": RELEVANCE_POLICY, "admission": ADMISSION_SCHEMA}


def _finite_timestamp(value: object) -> bool:
    return (type(value) is int or type(value) is float) and math.isfinite(value)


def _review_dependency_versions(card: dict, updates: dict[str, dict]) -> None:
    """Apply only exact, explicitly reviewed dependency version changes."""
    if not isinstance(updates, dict):
        raise ValueError("invalid_dependency_version_review")
    if not updates:
        return
    meta = beacon_of(card)
    dependencies = [*meta.get("dependencies", []), *card.get("dependencies", [])]
    for identity, change in updates.items():
        if (
            not isinstance(change, dict)
            or set(change) != {"from", "to", "rationale"}
            or type(change["from"]) is not int
            or type(change["to"]) is not int
            or min(change["from"], change["to"]) < 1
        ):
            raise ValueError("invalid_dependency_version_review")
        label(change["rationale"])
        matching = [dep for dep in dependencies if dep.get("artifact_id") == identity]
        if not matching or any(dep.get("version") != change["from"] for dep in matching):
            raise ValueError("dependency_source_pin_mismatch")
        for dep in matching:
            dep["version"] = change["to"]
    # beacon_of returns a copy. Store that updated new-version copy only.
    if "beacon" in card:
        card["beacon"] = meta
    elif "beacon_json" in card:
        card["beacon_json"] = json.dumps(meta, ensure_ascii=False, sort_keys=True)


def build_catalog(source_bytes: bytes, manifest: dict, *, as_of: float, require_verified_lessons: bool = False, lesson_results: dict | None = None) -> dict:
    """Build an owner-reviewed catalog, optionally requiring pinned local lesson checks.

    A batch pin, a review naming required checks or a separate results document
    also activates strict mode. Omitting the document can never waive a pin.
    The host must authenticate the evaluator before approving the manifest.
    """
    if type(require_verified_lessons) is not bool:
        raise ValueError("invalid_lesson_verification_mode")
    if not isinstance(source_bytes, bytes) or not _finite_timestamp(as_of):
        raise ValueError("invalid_catalog_source_or_time")
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    export = json.loads(source_bytes.decode("utf-8-sig"))
    if (
        not isinstance(export, dict)
        or export.get("schema") != "era-card-export-v1"
        or not isinstance(export.get("cards"), list)
        or len(export["cards"]) > 8192
        or not isinstance(export.get("snapshot_id"), str)
        or not export["snapshot_id"].strip()
    ):
        raise ValueError("invalid_pinned_card_export")
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != MANIFEST_SCHEMA
        or manifest.get("source_sha256") != source_hash
        or not isinstance(manifest.get("reviews"), list)
        or not isinstance(manifest.get("eligible_versions"), dict)
    ):
        raise ValueError("invalid_or_unpinned_review_manifest")
    label(manifest.get("revision"))
    label(manifest.get("reviewer"))
    if "namespace" in manifest:
        label(manifest["namespace"])
    by_id = {}
    for card in export["cards"]:
        if not isinstance(card, dict) or not isinstance(card.get("id"), str) or card["id"] in by_id:
            raise ValueError("duplicate_or_invalid_export_identity")
        label(card["id"])
        if type(card.get("version")) is not int or card["version"] < 1:
            raise ValueError("invalid_export_version")
        by_id[card["id"]] = card
    reviews = {}
    for review in manifest["reviews"]:
        if not isinstance(review, dict) or review.get("id") not in by_id or review["id"] in reviews:
            raise ValueError("unknown_or_duplicate_review_identity")
        reviews[review["id"]] = review
    for identity, version in manifest["eligible_versions"].items():
        if identity not in by_id or type(version) is not int or by_id[identity]["version"] != version:
            raise ValueError("eligible_source_version_unavailable")
    # Every admitted card is pinned to the same immutable review document.
    # Serializing and hashing all reviews for each card would be quadratic.
    manifest_hash = digest(manifest)
    strict = require_verified_lessons or lesson_results is not None or "lesson_results_sha256" in manifest or any("lesson_check" in r for r in reviews.values())
    batch_hash = manifest.get("lesson_results_sha256")
    verdicts = lesson_policy.index_results(lesson_results, batch_hash, source_hash, manifest["reviewer"]) if strict else None
    admission_schema = lesson_policy.VERIFIED_ADMISSION if strict else ADMISSION_SCHEMA
    admitted, held = [], []
    for identity, card in sorted(by_id.items()):
        review = reviews.get(identity)
        reasons = []
        if not review or review.get("disposition") != "migrate":
            reasons.append("owner_review_not_approved")
        if manifest["eligible_versions"].get(identity) != card["version"]:
            reasons.append("outside_eligible_versions")
        if card.get("retired", False) or card.get("status") not in READABLE:
            reasons.append("source_not_accepted_or_retired")
        if review:
            if type(review.get("source_version")) is not int or review.get("source_version") != card["version"] or review.get("source_sha256") != digest(card):
                reasons.append("source_card_pin_mismatch")
            admission = review.get("admission", {})
            if not isinstance(admission, dict) or admission.get("accepted") is not True:
                reasons.append("acceptance_not_reviewed")
                admission = {}
            for category in ("provenance", "rights", "cohort", "validity"):
                proof = admission.get(category)
                if (
                    not isinstance(proof, dict)
                    or proof.get("approved") is not True
                    or not isinstance(proof.get("evidence_ref"), str)
                    or not proof["evidence_ref"].strip()
                ):
                    reasons.append(category + "_not_reviewed")
            for key in ("valid_from", "valid_until"):
                value = card.get(key)
                if value is not None and not _finite_timestamp(value):
                    reasons.append("invalid_" + key)
            if not any(x.startswith("invalid_valid_") for x in reasons):
                if card.get("valid_from") is not None and as_of < card["valid_from"]:
                    reasons.append("source_not_yet_valid")
                if card.get("valid_until") is not None and as_of >= card["valid_until"]:
                    reasons.append("source_expired")
                if card.get("valid_from") is not None and card.get("valid_until") is not None and card["valid_from"] >= card["valid_until"]:
                    reasons.append("invalid_validity_interval")
        if strict:
            if verdicts is None or lesson_results is None:
                reasons.append("lesson_results_unavailable_or_unpinned")
            else:
                reason = lesson_policy.hold_reason(card, (review or {}).get("lesson_check"), verdicts.get(identity), lesson_results["verifier"])
                if reason:
                    reasons.append(reason)
        if not reasons:
            try:
                result = create_reviewed_version(
                    card,
                    conditions=review["conditions"],
                    relevance=review["relevance"],
                    reviewer=manifest["reviewer"],
                    rationale=review["rationale"],
                    freeform_disposition=review.get("freeform_disposition", "formalized"),
                )
                _review_dependency_versions(result, review.get("dependency_versions", {}))
                result.update(accepted=True, provenance_valid=True, rights_valid=True, cohort_valid=True, source_valid=True, validity_valid=True, eligible=True)
                result["catalog_admission"] = {
                    "schema": admission_schema,
                    "reviewed_at": as_of,
                    "source_snapshot": export["snapshot_id"],
                    "source_file_sha256": source_hash,
                    "source_card_sha256": digest(card),
                    "admitted_card_sha256": digest({key: value for key, value in result.items() if key != "catalog_admission"}),
                    "eligible_source_version": card["version"],
                    "evidence": copy.deepcopy(admission),
                    "dependency_version_review": copy.deepcopy(review.get("dependency_versions", {})),
                    "review_manifest_sha256": manifest_hash,
                }
                if strict:
                    if verdicts is None or not isinstance(batch_hash, str):
                        raise ValueError("lesson_results_not_bound")
                    result["catalog_admission"]["lesson_receipt"] = lesson_policy.receipt(manifest_hash, batch_hash, digest(card), digest(verdicts[identity]))
                from era.retrieval.query_selection import validate_delivery_card

                validate_delivery_card(result)
                admitted.append(result)
            except (KeyError, TypeError, ValueError) as exc:
                reasons.append("invalid_review_contract:" + str(exc))
        if reasons:
            held.append({"id": identity, "version": card["version"], "source_sha256": digest(card), "reasons": sorted(set(reasons))})
    return {
        "schema": CATALOG_SCHEMA,
        "revision": manifest["revision"],
        "built_as_of": as_of,
        **({"namespace": manifest["namespace"]} if "namespace" in manifest else {}),
        "policy_versions": {**POLICY_VERSIONS, "admission": admission_schema},
        **({"lesson_results_sha256": batch_hash if is_sha256(batch_hash) else None} if strict else {}),
        "eligible_versions": {card["id"]: card["version"] for card in admitted},
        "source_eligible_versions": dict(manifest["eligible_versions"]),
        "source": {"snapshot_id": export["snapshot_id"], "sha256": source_hash},
        "review_manifest_sha256": manifest_hash,
        "reviewer": manifest["reviewer"],
        "cards": admitted,
        "held_for_review": held,
        "counts": {"source": len(by_id), "admitted_new_versions": len(admitted), "held_for_review": len(held)},
        "all_source_cards_migrated": len(admitted) == len(by_id) and bool(by_id),
    }


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_owner_document_field")
    return result


def main(argv: list[str] | None = None) -> int:
    """Read a reviewed memory export and run the requested admission command."""
    from ..foundation.runtime_io import external_path, write_new_json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Pinned era-card-export-v1 JSON file")
    parser.add_argument("--review-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New memory file; existing files are never overwritten")
    parser.add_argument("--as-of", required=True, type=float, help="Explicit Unix timestamp for validity review")
    parser.add_argument("--require-verified-lessons", action="store_true", help="Hold lessons without independent owner-pinned local checks")
    parser.add_argument("--lesson-results", type=Path, help="Separate evaluator JSON pinned by the owner review manifest (activates strict mode)")
    args = parser.parse_args(argv)
    source, review, output = map(external_path, (args.input, args.review_manifest, args.output))
    if output in {source, review}:
        parser.error("output must be a new path, distinct from both inputs")
    results = None
    if args.lesson_results is not None:
        checks = external_path(args.lesson_results)
        if checks in {source, review, output}:
            parser.error("lesson results must be a separate evaluator file")
        results = json.loads(checks.read_text("utf-8-sig"), object_pairs_hook=_unique_pairs)
    catalog = build_catalog(
        source.read_bytes(),
        json.loads(review.read_text("utf-8-sig"), object_pairs_hook=_unique_pairs),
        as_of=args.as_of,
        require_verified_lessons=args.require_verified_lessons or args.lesson_results is not None,
        lesson_results=results,
    )
    # The shared writer preserves exclusive creation and Windows long paths.
    write_new_json(output, catalog)
    print(json.dumps({"output": str(output), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(), "counts": catalog["counts"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
