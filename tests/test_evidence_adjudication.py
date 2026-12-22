"""Network-independent checks for evidence adjudication and panel-to-FA follow-up."""

from copy import deepcopy
import json
import pytest

from era.experience import experience_intake as intake, fact_intake, fact_dialogue, novelty
from era.models import llm
from tests import test_interview_constraints as fixtures
from tests.test_interview_constraints import verdict
from tests.test_fact_trust_calibration import _card, _directed

interview = fixtures.interview

_CLAIM = "Orion premiered in Dublin."
_OTHER = dict(
    index=0,
    pin="a" * 64,
    statement="Orion was filmed in Oslo.",
    subject="Orion",
    value="Oslo",
    relation="show to location",
    period="",
    polarity="positive",
    status="attributed",
)


def _make(f):
    task, args, replies, calls = f
    item = args["positive_experience"]["items"][0]
    item.update(type="fact", result=_CLAIM, evidence=_CLAIM, check="The announcement names the location.")
    args["journal"] = _CLAIM
    return task, args, replies, calls


def _answer(relation="none", assessment="reported", question=""):
    return dict(
        verdict({}),
        fact_checks=[dict(item=0, assessment=assessment, relation=relation, compared=[] if relation == "none" else [0], support=_CLAIM, question=question)],
    )


def test_no_panel_for_new_and_no_truth_from_incoming_quote(interview):
    task, args, replies, calls = _make(interview)
    replies.append(_answer())
    r = intake.review(task, **args)
    assert r["state"] == "ready" and r["fact_checks"][0]["disposition"] == "attributed"
    assert len(calls) == 1 and not calls[0]["fact_context"][0]["memory"]


def test_same_origin_and_no_new_information(interview):
    task, args, replies, calls = _make(interview)
    args["journal"] = "\n".join(json.dumps(dict(source_id=str(i), source_type="article")) + "\n" + _CLAIM for i in [3, 7])
    q = "Which independent programme confirms the city, apart from these two copies?"
    replies.append(_answer(question=q))
    r = intake.review(task, **args)
    assert r["state"] == "clarification_required" and r["questions"][0]["question"] == q
    assert calls[0]["fact_context"][0]["duplicate_only"]
    repeat = intake.review(task, **args, previous=[dict(r, previous_experience=args["positive_experience"])])
    assert repeat["state"] == "clarification_required" and repeat["unresolved"] and not repeat["questions"] and len(calls) == 1


@pytest.mark.parametrize("reason", ["insufficient", "contradicted", "restated"])
def test_disputed_or_unsubstantiated_needs_an_answer(interview, reason):
    task, args, replies, _ = _make(interview)
    replies.append(_answer(assessment=reason, question="Which announcement records the premiere rather than the filming location?"))
    r = intake.review(task, **args)
    assert r["state"] == "clarification_required" and r["fact_checks"][0]["needs_evidence"] and r["questions"][0]["field"] == "check"


def test_related_panel_question_via_fa_and_reassessment(interview, monkeypatch):
    task, args, _, _ = _make(interview)
    args["prior_facts"] = {"0": [_OTHER]}
    calls = []

    def invoke(role, tier, system, user, **kwargs):
        schema = kwargs["response_format"]["json_schema"]["name"]
        data = json.loads(user)
        calls.append((role, schema))
        if schema == "era_experience_intake_v1":
            assert data["fact_context"][0]["memory"] == [_OTHER]
            return _answer("complements")
        if schema == "era_fact_inquiry_v1":
            if "strict" in system.splitlines()[1] and not data["history"]:
                return dict(issues=[dict(field="when", issue="Distinguish opening night from production.")])
            return dict(issues=[])
        assert schema == "era_fact_followup_v1" and role == "fa"
        return dict(when="Does the announcement refer to opening night?")

    monkeypatch.setattr(llm, "ask_role_json", invoke)
    r = intake.review(task, **args)
    assert [role for role, _ in calls] == ["fa", "judge", "judge", "judge", "fa"]
    assert r["state"] == "clarification_required" and r["questions"] == [
        dict(item=0, field="when", reason="unclear", question="Does the announcement refer to opening night?")
    ]
    prior = dict(r, previous_experience=deepcopy(args["positive_experience"]))
    args["positive_experience"]["items"][0]["when"] = "Opening night at the venue"
    revised = intake.review(task, **args, previous=[prior])
    assert revised["state"] == "ready" and not revised["questions"]
    assert [role for role, _ in calls[5:]] == ["fa", "judge", "judge", "judge"]
    assert revised["fact_checks"][0]["panel_issues"] == []


def test_stop_after_reworded_claim_without_new_evidence(interview):
    task, args, replies, _ = _make(interview)
    replies.append(_answer(assessment="restated", question="Which observation backs this statement?"))
    first = intake.review(task, **args)
    previous = dict(first, previous_experience=deepcopy(args["positive_experience"]))
    args["positive_experience"]["items"][0]["check"] = "I only have two accounts repeating this."
    replies.append(_answer(assessment="restated", question="Can you provide the original observation?"))
    second = intake.review(task, **args, previous=[previous])
    assert second["state"] == "clarification_required" and not second["questions"]
    assert second["unresolved"][0]["field"] == "check"


def test_conflict_without_a_model_question_is_routed_to_fa(interview, monkeypatch):
    task, args, _, _ = _make(interview)
    prior = dict(_OTHER, statement="Orion premiered in Oslo.")
    calls = []

    def invoke(role, tier, system, user, **kwargs):
        assert role == "fa"
        calls.append(kwargs["response_format"]["json_schema"]["name"])
        if len(calls) == 1:
            return _answer("conflicts", "corroborated")
        assert json.loads(user)["memory"] == [prior]
        return dict(check="Which programme distinguishes the first showing from later dates?")

    monkeypatch.setattr(llm, "ask_role_json", invoke)
    result = intake.review(task, **args, prior_facts={"0": [prior]})
    assert calls == ["era_experience_intake_v1", "era_fact_followup_v1"]
    assert result["state"] == "clarification_required" and result["questions"][0]["field"] == "check"


def test_cannot_send_unseen_alternative_to_the_author(monkeypatch):
    monkeypatch.setattr(llm, "ask_role_json", lambda *a, **kw: dict(check="Was it in Oslo?"))
    with pytest.raises(ValueError, match="invalid_fact_followup"):
        fact_dialogue._ask(dict(result=_CLAIM), [dict(field="check")], [], [_OTHER], dict(assessment="reported", relation="agrees"))


def test_cannot_skip_a_memory_comparison(interview):
    task, args, replies, _ = _make(interview)
    replies.extend([_answer(), _answer()])
    with pytest.raises(ValueError, match="invalid_review"):
        intake.review(task, **args, prior_facts={"0": [_OTHER]})


def test_paraphrases_stay_on_hold_after_rewording_the_check():
    a = "The shipment reached the depot."
    b = "The depot received the shipment."
    journal = "\n".join(json.dumps(dict(source_id=str(i), source_type="text")) + "\n" + s for i, s in enumerate([a, b], 1))
    items = [dict(type="fact", result=a, evidence=a, check="Two sources agree.")]
    ctx = fact_intake.context(items, journal, {})
    assert ctx[0]["distinct_passages"] == 2 and not ctx[0]["duplicate_only"]
    answer = _answer(assessment="restated", question="Which observation records the actual receipt?")
    answer["fact_checks"][0]["support"] = a
    questions = []
    first = fact_intake.assess(answer, ctx, items, questions, [])
    assert first[0]["disposition"] == "hold" and len(questions) == 1
    items[0]["check"] = "The accounts certainly agree."
    answer["fact_checks"][0]["assessment"] = "reported"
    second = fact_intake.assess(answer, ctx, items, [], [dict(fact_checks=first)])
    assert second[0]["needs_evidence"]
    answer["fact_checks"][0]["question"] = ""
    with pytest.raises(ValueError):
        fact_intake.assess(answer, ctx, items, [], [dict(fact_checks=first)])


def test_mismatched_negation_is_not_corroboration():
    answer = _answer(assessment="corroborated", question="How does the passage establish that this event took place?")
    quote = "Orion never premiered in Dublin."
    answer["fact_checks"][0].update(support=quote)
    items = [dict(type="fact", result=_CLAIM, evidence=quote)]
    questions = []
    (row,) = fact_intake.assess(answer, fact_intake.context(items, quote, {}), items, questions, [])
    assert row["disposition"] == "hold" and questions[0]["reason"] == "inconsistent"


def test_distinct_details_of_same_subject_are_panel_candidates():
    old = _directed(_card("a", "May"), "identify", "departure date")
    new = _directed(_card("b", "June"), "identify", "arrival date")
    assert novelty.link(new, old) == "fact_complement"
