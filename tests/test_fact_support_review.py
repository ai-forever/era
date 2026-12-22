"""Control pairs for fact support, changed objections and focused follow-ups."""

import pytest

from era.core.decision_policy import decision_mode
from era.experience import fact_intake, fact_investigation, intake_followup
from era.experience.intake_verdicts import Invalid
from tests import test_source_dependence as prior


def _check(response, journal, old=None, final=False, evidence=None):
    items = [prior._item()]
    context = fact_intake.context(items, journal, {}, evidence)
    history = [{"fact_checks": [old]}] if old else []
    return fact_intake.assess(response, context, items, [], history, journal=journal, no_additional_input=final)[0]


def test_all_claim_substrings_and_source_labels_are_not_additional_observations():
    raw = prior._CLAIM
    old = _check(prior._script(h1="bare", anchor="", question=prior._QUERY), raw)
    for i in range(len(raw)):
        for end in range(i + 1, len(raw) + 1):
            try:
                check = _check(prior._script(anchor=raw[i:end]), raw, old, True)
            except Invalid:
                assert not any(c.isalnum() for c in raw[i:end])
                continue
            assert not check["findings"]["grounded"] and check["needs_evidence"]
    for prefix in ("As reported in the district gazette", "Согласно этим данным"):
        for anchor in (prefix, prefix + " " + raw):
            assert not _check(prior._script(anchor=anchor), prefix + " " + raw)["findings"]["grounded"]


@pytest.mark.parametrize("mode", ["strict", "soft"])
@pytest.mark.parametrize(
    "category,value", [("h1", "bare"), ("h1", "missing"), ("h2", "contradiction"), ("h2", "material_gap"), ("h3", "ambiguous"), ("h3", "mismatch")]
)
def test_review_changes_only_on_relevant_new_information(mode, category, value):
    raw = prior._CLAIM + "\n" + prior._BASIS
    with decision_mode(mode):
        old = _check(prior._script(question=prior._QUERY, **{category: value}), raw)
        for addition in ("", "\nFerries arrive at port at ten."):
            held = _check(prior._script(), raw + addition, old)
            assert held["needs_evidence"] and held["confidence"] == old["confidence"]
        if mode == "strict":
            assert _check(prior._script(), raw, old, True)["needs_evidence"]
        detail = "The gate motion detector separately logged movement at noon."
        new = _check(prior._script(anchor=detail), raw + "\n" + detail, old)
        assert not new["needs_evidence"] and new["reconsideration"][0]["reason"] == "new_observation"


def test_final_review_distinguishes_overlooked_detail_from_cosmetic_edit():
    raw = prior._CLAIM + "\n" + prior._BASIS
    old = _check(prior._script(h1="missing", anchor="", question=prior._QUERY), raw)
    assert _check(prior._script(), raw, old)["needs_evidence"]
    fresh = _check(prior._script(), raw, old, True)
    assert not fresh["needs_evidence"] and fresh["reconsideration"][0]["reason"] == "overlooked_detail"
    start, end = fresh["findings"]["anchor_span"]
    assert raw[start:end] == prior._BASIS


def test_new_version_of_same_root_reopens_without_multiplying_support():
    root = dict(prior._root(), observation_sha256="b" * 64)
    old = _check(prior._script(h1="missing", anchor="", question=prior._QUERY), prior._CLAIM, evidence={"0": {"origins": [root]}})
    observation = dict(root, observation_sha256="c" * 64)
    updated = {"0": {"origins": [observation]}}
    assert fact_intake.evidence_changed([prior._item()], [dict(fact_checks=[old])], updated)
    updated["0"]["origins"].append(dict(observation, root_sha256="d" * 64))
    new = _check(prior._script(anchor=""), prior._CLAIM, old, evidence=updated)
    assert new["verified_origins"] == 1 and not new["needs_evidence"]
    assert fact_investigation.numeric_conflict("Box weighs 2 kg.", "Box weighs 8 kg.")


def test_one_missing_observation_is_not_four_author_edits():
    queries = [dict(item=0, field=f, reason="unsupported", question=prior._QUERY) for f in ("status", "result", "check", "evidence")]
    checks = [dict(item=0, needs_evidence=True)]
    assert intake_followup.focus_fact_gaps(queries, checks, [{}]) == [queries[2]]
    assert checks[0]["dependent_fields"] == ["status", "result", "evidence"]
    checks = [dict(item=0, needs_evidence=True)]
    assert intake_followup.focus_fact_gaps(queries, checks, [{"evidence": "unsupported"}]) == queries[2:]
