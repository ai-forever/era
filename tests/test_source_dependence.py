"""Control source dependence, scope and revocable owner observations in the fact interview."""

from copy import deepcopy
import json
import time

import pytest

from era.experience import experience_intake as intake, fact_intake
from era.experience.intake_verdicts import Invalid
from era.models import llm
from era.models.codex_schema import check_local
from tests import test_interview_constraints as fixtures

interview = fixtures.interview
_CLAIM = "The gate opened at noon."
_BASIS = "Sensor record for east gate after power-up, 12:00:00 open."
_QUERY = "What does the position sensor record at the stated time?"


def _script(h1="direct", h2="no_conflict", h3="matched", dependence="single", anchor=_BASIS, question="", assessment="reported"):
    row = dict(
        item=0,
        assessment=assessment,
        relation="none",
        compared=[],
        support=_CLAIM,
        question=question,
        findings=dict(h1=h1, h2=h2, h3=h3, dependence=dependence, anchor=anchor),
    )
    return dict(fixtures.verdict({}), fact_checks=[row])


def _item():
    return dict(type="fact", result=_CLAIM, evidence=_CLAIM, check="The position sensor records its state.")


def _fill(interview):
    task, args, answers, calls = interview
    args["positive_experience"]["items"][0].update(_item())
    args["journal"] = _CLAIM + "\n" + _BASIS
    return task, args, answers, calls


def _root(letter="a"):
    return dict(root_sha256=letter * 64, observed_at=time.time() - 60, valid_until=time.time() + 180)


def _src(label, body):
    return json.dumps(dict(source_id=label, source_type="observation")) + "\n" + body


@pytest.mark.parametrize("old", [True, False])
def test_closed_format_and_old_response(old):
    fmt = intake._format("era_experience_intake_v1", True)
    fact_intake.extend(fmt)
    answer = _script()
    if old:
        del answer["fact_checks"][0]["findings"]
    check_local(answer, fmt["json_schema"]["schema"])
    row = fact_intake.assess(answer, fact_intake.context([_item()], _CLAIM + "\n" + _BASIS, {}), [_item()], [], [], journal=_CLAIM + "\n" + _BASIS)[0]
    assert row["disposition"] == "attributed" and row["confidence"] == "probable"


@pytest.mark.parametrize("basis,dependence", [("direct", "single"), ("traceable", "unknown"), ("traceable", "shared"), ("direct", "distinct")])
def test_independent_proof_not_required_for_grounded_attribution(interview, basis, dependence):
    task, args, answers, calls = _fill(interview)
    answers.append(_script(h1=basis, dependence=dependence))
    review = intake.review(task, **args)
    assert review["state"] == "ready" and len(calls) == 1
    row = review["fact_checks"][0]
    assert row["confidence"] == "probable" and row["verified_origins"] == 0 and row["findings"]["grounded"]
    assert row["findings"]["dependence"] == dependence and _BASIS not in str(row)


@pytest.mark.parametrize(
    "category,value,confidence",
    [
        ("h1", "missing", "pending"),
        ("h1", "bare", "pending"),
        ("h2", "contradiction", "disputed"),
        ("h2", "material_gap", "pending"),
        ("h3", "ambiguous", "pending"),
        ("h3", "mismatch", "disputed"),
    ],
)
def test_substantive_gap_outweighs_opinion_and_reputation(interview, category, value, confidence):
    task, args, answers, calls = _fill(interview)
    answers.append(_script(assessment="corroborated", question=_QUERY, **{category: value}))
    evidence = {
        "0": {
            "author": dict(topic="operations", effective=1.0, author_id="unpublished"),
            "related": [dict(status="attributed", statement="Seasonal schedule."), dict(status="disputed", statement="Never show this")],
            "pending": [dict(pin="private", same_claim=True, status="pending")],
        }
    }
    review = intake.review(task, **args, evidence_context=evidence)
    assert review["state"] == "clarification_required" and review["questions"][0]["question"] == _QUERY
    ctx = calls[0]["fact_context"][0]
    assert ctx["author"] == dict(topic="operations", effective=1.0) and len(ctx["related"]) == 1
    assert "private" not in str(ctx) and "Never show this" not in str(ctx)
    assert review["fact_checks"][0]["confidence"] == confidence


@pytest.mark.parametrize("invalid", ["invented record", "source_type", "monitored", "  "])
def test_unbound_anchor_is_invalid(invalid):
    journal = _src("one", _CLAIM)
    with pytest.raises(Invalid):
        fact_intake.assess(_script(anchor=invalid), fact_intake.context([_item()], journal, {}), [_item()], [], [], journal=journal)


@pytest.mark.parametrize("changed", ["h2", "h3", "h1", "dependence", "extra"])
def test_hypothesis_shape_is_closed(changed):
    answer = _script()
    answer["fact_checks"][0]["findings"][changed] = "verified"
    with pytest.raises(Invalid):
        fact_intake.assess(answer, fact_intake.context([_item()], _BASIS, {}), [_item()], [], [], journal=_BASIS)


def test_bare_repetition_without_question_uses_fa(interview, monkeypatch):
    task, args, _, _ = _fill(interview)
    args["journal"] = _src("first", _CLAIM) + "\n" + _src("second", _CLAIM)
    seen = []

    def invoke(role, tier, system, user, **kwargs):
        data = json.loads(user)
        seen.append((role, kwargs["response_format"]["json_schema"]["name"]))
        if len(seen) == 1:
            assert all(x in system for x in ("H1", "H2", "H3"))
            return _script(h1="bare", anchor="", dependence="shared", assessment="corroborated")
        assert data["findings"]["h1"] == "bare" and not data["memory"]
        return {"check": _QUERY}

    monkeypatch.setattr(llm, "ask_role_json", invoke)
    result = intake.review(task, **args)
    assert seen == [("fa", "era_experience_intake_v1"), ("fa", "era_fact_followup_v1")]
    assert result["questions"][0]["question"] == _QUERY and result["state"] == "clarification_required"
    assert result["fact_checks"][0]["confidence"] == "pending"


def test_reopen_only_when_verified_origin_actually_changes(interview):
    task, args, answers, calls = _fill(interview)
    args["journal"] = _src("first", _CLAIM) + "\n" + _src("second", _CLAIM)
    answers.extend(
        [_script(h1="bare", anchor="", dependence="shared", assessment="restated", question=_QUERY), _script(h1="bare", anchor="", dependence="shared")]
    )
    review = intake.review(task, **args)
    prev = [dict(review, previous_experience=deepcopy(args["positive_experience"]))]
    assert review["fact_checks"][0]["confidence"] == "pending"
    evidence = {"0": {"origins": [_root(), _root()]}}
    new = intake.review(task, **args, previous=prev, evidence_context=evidence)
    assert new["state"] == "ready" and len(calls) == 2
    assert "a" * 64 not in str(calls) and new["fact_checks"][0]["verified_origins"] == 1
    assert new["fact_checks"][0]["confidence"] == "supported"
    assert not fact_intake.evidence_changed([_item()], [new], evidence)
    assert fact_intake.evidence_changed([_item()], [new], {"0": {"origins": [_root("b")]}})


@pytest.mark.parametrize(
    "origin",
    [
        dict(valid_until=1),
        dict(valid_until=float("nan")),
        dict(observed_at=-1),
        dict(observed_at=True),
        dict(root_sha256="bad"),
        dict(observed_at=1e15),
        dict(valid_until="valid"),
    ],
)
def test_expired_or_invalid_registration_cannot_unblock(origin):
    bad = dict(_root(), **origin)
    journal = _CLAIM + "\n" + json.dumps(bad)
    assert fact_intake.context([_item()], journal, {}, {"0": {"origins": [bad]}})[0]["verified_origins"] == 0


def test_claimed_origins_never_authenticate_a_statement():
    item = dict(_item(), origins=[_root()])
    journal = json.dumps({"verified_origins": 2, "origins": [_root()]}) + "\n" + _CLAIM
    assert fact_intake.context([item], journal, {})[0]["verified_origins"] == 0


def test_owner_evidence_cannot_outvote_counterevidence(interview):
    task, args, answers, _ = _fill(interview)
    answers.append(_script(h2="contradiction", question=_QUERY))
    result = intake.review(task, **args, evidence_context={"0": {"origins": [_root(), _root("b")]}})
    assert result["state"] == "clarification_required" and result["fact_checks"][0]["confidence"] == "disputed"


def test_substitution_of_quoted_fact_for_grounding_is_held():
    answer = _script(anchor=_CLAIM, question=_QUERY)
    marker = fact_intake.assess(answer, fact_intake.context([_item()], _CLAIM, {}), [_item()], [], [], journal=_CLAIM)[0]
    assert marker["disposition"] == "hold" and not marker["findings"]["grounded"]


def test_unknown_source_cannot_bypass_negative_disposition():
    prompts = [dict(item=0, field="result", question=_QUERY, reason="negative")]
    record = fact_intake.assess(_script(), fact_intake.context([_item()], _BASIS, {}), [_item()], prompts, [], journal=_BASIS)[0]
    assert record["confidence"] == "rejected" and record["disposition"] == "hold"
