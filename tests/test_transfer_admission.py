"""Owner-only transfer of checks on exact source lessons, independent of task score."""

import copy
import json

import pytest

from era.core.card_contract import digest, validate_query_catalog
from era.hosts.memory_admission import build_catalog, main
from era.hosts.query_fa import _metadata, _read_card
from era.retrieval.query_selection import select_query

from tests.test_memory_manifest import _review


def _input():
    raw, manifest = _review(2)
    results = {"schema": "era-lesson-results-v1", "source_sha256": manifest["source_sha256"], "verifier": "external-checker", "results": []}
    for i, decision in enumerate(manifest["reviews"]):
        binding = {"task_id": f"private-task-{i}", "trace_sha256": digest(["trace", i])}
        ids = ["private-subject-check", "private-attachment-check"]
        decision["lesson_check"] = {**binding, "check_ids": ids}
        results["results"].append(
            {
                **binding,
                "id": decision["id"],
                "source_version": decision["source_version"],
                "source_sha256": decision["source_sha256"],
                "scope": "lesson",
                "checks": [{"id": name, "verdict": "passed"} for name in ids],
            }
        )
    manifest["lesson_results_sha256"] = digest(results)
    return raw, manifest, results


def _build(raw, manifest, results, expected):
    before = copy.deepcopy((manifest, results))
    out = build_catalog(raw, manifest, as_of=100, require_verified_lessons=True, lesson_results=results)
    assert (manifest, results) == before
    checked = validate_query_catalog(out, now=101)
    assert checked["admitted_count"] == expected
    assert out["counts"]["held_for_review"] == 2 - expected
    return out


def test_strict_scope_and_private_evidence():
    raw, manifest, results = _input()
    out = _build(raw, manifest, results, 2)
    card = out["cards"][0]
    assert card["version"] == 2
    assert card["catalog_admission"]["lesson_receipt"]["result_sha256"] == digest(results["results"][0])
    result = select_query(out["cards"], "dispatch", address=card["beacon"]["address"], budget=6000)
    assert result["materials"]
    for document in (out, _read_card(card, _metadata(card)), result["materials"]):
        rendered = json.dumps(document)
        for marker in ["private-task-", "private-subject-check", "external-checker", results["results"][0]["trace_sha256"]]:
            assert marker not in rendered
    assert "lesson_receipt" not in json.dumps(result["materials"])


def test_no_autoapproval_and_no_fallback_to_worker_or_legacy_manifest():
    raw, old = _review(2)
    original = build_catalog(raw, old, as_of=100)
    assert "lesson_results_sha256" not in original
    assert validate_query_catalog(original, now=101)["admitted_count"] == 2
    assert _build(raw, old, None, 0)["cards"] == []
    raw, manifest, results = _input()
    assert not build_catalog(raw, manifest, as_of=100)["cards"]
    assert not build_catalog(raw, old, as_of=100, lesson_results=results)["cards"]
    manifest["reviews"][0]["admission"]["rights"]["approved"] = False
    assert "rights_not_reviewed" in _build(raw, manifest, results, 1)["held_for_review"][0]["reasons"]
    manifest["reviews"][0]["disposition"] = "hold"
    assert "owner_review_not_approved" in _build(raw, manifest, results, 1)["held_for_review"][0]["reasons"]


@pytest.mark.parametrize("verdict", ["failed", "unknown", "task_passed", True, None, 1])
def test_one_unsuccessful_local_check_holds_only_that_lesson(verdict):
    raw, manifest, results = _input()
    results["results"][0]["checks"][1]["verdict"] = verdict
    manifest["lesson_results_sha256"] = digest(results)
    out = _build(raw, manifest, results, 1)
    assert out["cards"][0]["id"] == "parcel-1"
    assert out["held_for_review"][0]["reasons"] == ["lesson_check_not_passed"]


@pytest.mark.parametrize(
    "change",
    [
        {"source_version": 2},
        {"source_version": True},
        {"source_sha256": "1" * 64},
        {"task_id": "other-task"},
        {"trace_sha256": "1" * 64},
        {"scope": "task"},
        {"checks": []},
        {"checks": [{"id": "private-subject-check", "verdict": "passed"}] * 2},
        {"checks": [{"id": "private-subject-check", "verdict": "passed"}, {"id": "other", "verdict": "passed"}]},
    ],
)
def test_result_binding_and_required_check_set(change):
    raw, manifest, results = _input()
    results["results"][0].update(change)
    manifest["lesson_results_sha256"] = digest(results)
    _build(raw, manifest, results, 1)


def test_forged_incomplete_or_ambiguous_evaluator_batch():
    raw, manifest, results = _input()
    results["verifier"] = "other-checker"
    _build(raw, manifest, results, 0)
    results["verifier"] = "OWNER"
    manifest["lesson_results_sha256"] = digest(results)
    _build(raw, manifest, results, 0)
    results["verifier"] = "external-checker"
    results["results"].pop()
    manifest["lesson_results_sha256"] = digest(results)
    _build(raw, manifest, results, 1)
    results["results"] *= 2
    manifest["lesson_results_sha256"] = digest(results)
    _build(raw, manifest, results, 0)


def test_receipt_rechecked_on_read_and_policy_cannot_be_silently_removed():
    raw, manifest, results = _input()
    out = _build(raw, manifest, results, 2)
    admissions = [card["catalog_admission"] for card in out["cards"]]
    admissions[0]["lesson_receipt"] = admissions[1]["lesson_receipt"]
    with pytest.raises(ValueError, match="lesson_result_binding"):
        validate_query_catalog(out, now=101)
    out = _build(raw, manifest, results, 2)
    out.pop("lesson_results_sha256")
    with pytest.raises(ValueError, match="unsupported_policy_versions"):
        validate_query_catalog(out, now=101)


def test_evaluator_cli(tmp_path):
    raw, manifest, results = _input()
    source, review, checks, out = [tmp_path / name for name in ("source", "manifest", "results", "catalog")]
    source.write_bytes(raw)
    review.write_text(json.dumps(manifest), "utf-8")
    checks.write_text(json.dumps(results), "utf-8")
    args = ["--input", str(source), "--review-manifest", str(review), "--as-of", "100", "--output", str(out), "--require-verified-lessons"]
    assert main([*args, "--lesson-results", str(checks)]) == 0
    assert json.loads(out.read_text("utf-8")) == _build(raw, manifest, results, 2)
