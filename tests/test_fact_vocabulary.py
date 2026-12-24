"""Cross-domain contract checks for role, measurement and evidence agreement."""

from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from era.core.decision_policy import decision_mode
from era.core.fact_lookup import select
from era.core.fact_vocabulary import canonical_pair, directed_fact
from era.core.instruction_review import seal_review, validate_review
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError
from era.experience import memory_situation
from era.hosts import fact_review


def _card(subject, value, statement, category, target):
    return dict(
        id="sample",
        claim=dict(
            subject=subject, value=value, statement=statement, period="", polarity="positive", goal="identify " + target, relation=category + " to " + target
        ),
    )


_Q = "Who helped the gallery print a poster?"
_ROLE = "poster collaborator"
_DETAIL = "poster printing collaborator"
_QUERY = "How much did the turbine boost output?"
_AMOUNT = dict(goal="identify output gain amount", relation="turbine to output gain amount")
_OBSERVATION = _card("The turbine", "half", "The turbine boosted its output by half.", "turbine", "output gain proportion")


def _agreement(text, role_target, votes, decisions=("equivalent", "equivalent"), first=_ROLE, *, reverse=False):
    ctx = "isolated-owner"
    fragment = TaskFragments(text, ctx).items[0]

    def labels(target):
        return dict(
            schema=DUAL_SCHEMA,
            action_fragment_id=fragment["fragment_id"],
            goal="identify " + target,
            relation="gallery to " + target,
            constraints=[],
            constraint_evidence=[],
            requested_sources=[],
            coverage=[],
            subquestions=[],
            unresolved_discriminators=[],
        )

    def model(role, tier, system, user, **kwargs):
        if "[READ PARAPHRASE]" in system:
            req = json.loads(user)
            votes.append(role)
            assert req["payload"]["action"]["source_quote"] == text
            assert "the artist" not in user
            return dict(proposal_sha256=req["proposal_sha256"], verdict=decisions[role == "verifier"])
        return labels(role_target if (role == "verifier") != reverse else first)

    with patch.object(memory_situation.llm, "ask_role_json", side_effect=model):
        return memory_situation.resolve_situation(text, task_scope=ctx)


@pytest.mark.parametrize("reverse", [False, True])
def test_modified_role_requires_two_confirmations_and_retains_the_binding(reverse):
    votes = []
    reading = _agreement(_Q, _DETAIL, votes, reverse=reverse)
    assert votes == ["fa", "verifier"]
    assert reading["relation"] == "gallery to poster collaborator"
    assert canonical_pair("identify " + _ROLE, "gallery to " + _ROLE) != canonical_pair("identify " + _DETAIL, "gallery to " + _DETAIL)
    validate_review(reading)
    for target in (_ROLE, _DETAIL):
        card = _card("The gallery", "the artist", "The gallery printed a poster alongside the artist.", "gallery", target)
        state, selected, _ = select([card], reading, _Q)
        assert state == "selected" and selected[0]["id"] == card["id"]
        if target == _DETAIL:
            assert selected[0]["has_requirements"] and "has_requirements" not in card
            direct = dict(goal=reading["goal"], relation=reading["relation"])
            assert select([card], direct, _Q)[1][0]["requires_alignment"]
            assert not select([card], direct, _Q.replace("print", "design"))[1]
            card["claim"]["statement"] = "The gallery designed a poster alongside the artist."
            assert not select([card], direct, _Q)[1]
    altered = deepcopy(reading)
    altered["encoding_evidence"]["review"]["alignment"]["confirmations"].pop("verifier")
    seal_review(altered)
    with pytest.raises(SituationEncodingError):
        validate_review(altered)


@pytest.mark.parametrize("decisions", [("different", "equivalent"), ("equivalent", "uncertain"), ("uncertain", "uncertain")])
def test_abstention_or_opposition_blocks_modified_role(decisions):
    votes = []
    with pytest.raises(SituationEncodingError):
        _agreement(_Q, _DETAIL, votes, decisions)
    assert votes == ["fa", "verifier"]


@pytest.mark.parametrize(
    "question,target",
    [
        (_Q.replace("print", "discuss"), _DETAIL),
        (_Q.replace("print", "not print"), _DETAIL),
        (_Q.replace("a poster", "a leaflet"), _DETAIL),
        (_Q, "poster design collaborator"),
        (_Q, "poster proposed collaborator"),
        (_Q, "printing collaborator"),
    ],
)
def test_no_automatic_action_equivalence(question, target):
    votes = []
    with pytest.raises(SituationEncodingError):
        _agreement(question, target, votes)
    assert not votes


def test_distinct_unseen_event_can_be_independently_reviewed():
    votes = []
    _agreement("Which crew helped the studio record the concert?", "concert recording collaborator", votes, first="concert collaborator")
    assert votes == ["fa", "verifier"]


def test_retention_of_literal_possessive_without_conflating_plural():
    question = "Who leads the artist's studio?"
    claim = _card("The artist's studio", "the curator", "The artist's studio is led by the curator.", "artist's studio", "leader")
    target = "identify leader"
    rel = "artist's studio to leader"
    assert directed_fact(target, rel)
    assert canonical_pair(target, rel) == canonical_pair(target, rel.replace("'", "’"))
    assert canonical_pair(target, rel) != canonical_pair(target, rel.replace("'", ""))
    situation = dict(goal=target, relation=rel.replace("'", "’"))
    assert select([claim], situation, question.replace("'", "’"))[0] == "selected"
    assert select([claim], situation, question.replace("artist", "Potter"))[0] == "empty"
    assert directed_fact("identify award", "writers' guild to award")


@pytest.mark.parametrize(
    "bad",
    [
        "director''s office",
        "direct'or office",
        "unknown's office",
        "not's office",
        "office's",
        "to's owner",
        "artist's NOT office",
        "artist;'s office",
        "'s office",
    ],
)
def test_invalid_possessive_or_control_label(bad):
    assert not directed_fact("identify head", bad + " to head")


def test_source_attribution_does_not_change_the_dimension_or_certify_truth():
    item = deepcopy(_OBSERVATION)
    item["claim"]["statement"] = "An excerpt reads: " + item["claim"]["statement"]
    state, chosen, _ = select([item], _AMOUNT, _QUERY)
    assert state == "selected" and chosen[0]["has_requirements"]
    item["claim"]["statement"] = "It is not the case that " + item["claim"]["statement"]
    assert not select([item], _AMOUNT, _QUERY)[1]


def test_unitless_question_only_selects_a_verifiable_proportion():
    state, chosen, _ = select([_OBSERVATION], _AMOUNT, _QUERY)
    assert state == "selected" and chosen[0]["has_requirements"] and "has_requirements" not in _OBSERVATION
    assert canonical_pair(_OBSERVATION["claim"]["goal"], _OBSERVATION["claim"]["relation"]) != canonical_pair(**_AMOUNT)
    other = _card("The rover", "ten percent", "The rover lengthened battery life by ten percent.", "rover", "lifetime extension proportion")
    state, chosen, _ = select(
        [other], dict(goal="determine lifetime extension", relation="rover to lifetime extension"), "What was the battery lifetime extension for the rover?"
    )
    assert state == "selected" and chosen[0]["has_requirements"]


@pytest.mark.parametrize("delta", ["in dollars", "in absolute terms", "in USD", "in euros", "in percentage points", "in basis points", "without the upgrade"])
def test_open_quantity_match_never_satisfies_explicit_units(delta):
    for goal in (_AMOUNT, dict(goal="identify output gain proportion", relation="turbine to output gain proportion")):
        assert not select([_OBSERVATION], goal, _QUERY[:-1] + " " + delta + "?")[1]


@pytest.mark.parametrize(
    "field,value",
    [
        ("value", "half a euro"),
        ("value", "any percent"),
        ("subject", "The motor"),
        ("polarity", "negative"),
        ("statement", "A claim which was not substantiated."),
        ("relation", "faculty to output gain proportion"),
    ],
)
def test_nonidentical_addresses_require_literal_grounding_before_review(field, value):
    card = deepcopy(_OBSERVATION)
    card["claim"][field] = value
    assert not select([card], _AMOUNT, _QUERY)[1]


@pytest.mark.parametrize("dissent", ["fa", "verifier"])
@pytest.mark.parametrize("statement", ["The turbine boosted its output to half.", "The turbine lowered its output by half."])
def test_direction_and_scale_require_agreement_on_evidence(dissent, statement):
    """Distinguish a candidate from permission to return the cited value."""
    item = deepcopy(_OBSERVATION)
    item["claim"]["statement"] = item["quote"] = statement
    _, candidates, _ = select([item], _AMOUNT, _QUERY)
    assert candidates[0]["requires_alignment"] and candidates[0]["has_requirements"]
    calls = []

    def ballot(network, key, task, oid, system, role, data, props):
        calls.append(role)
        assert data["question"] == _QUERY and data["requested"] == _AMOUNT
        assert data["claims"][0]["citation"] == statement
        assert data["claims"][0]["value"] == "half"
        assert data["claims"][0]["relation"] == item["claim"]["relation"]
        if system.startswith("ERA_FACT_ARBITRATION_V1"):
            assert role == "fa" and dissent == "verifier"
            assert data["kernel"] == ["verifier_objection"]
            assert data["verifier"] == dict(decision="contradiction", issue="relation", quote=statement)
            return dict(decision="no", comparison="conflict", quote="", reason="Scale or direction differs from the original question.")
        assert not any(k in data for k in ("fa", "verifier"))
        if role == dissent:
            return dict(decision="contradiction", issue="relation", quote=statement)
        return dict(decision="supported", issue="none", quote=statement)

    task = dict(situation=_AMOUNT, envelope=dict(text=_QUERY))
    with decision_mode("soft"), patch.object(fact_review, "_call", side_effect=ballot):
        result = fact_review.check(None, "owner", task, "check", candidates, "", "")
    assert sorted(calls) == ["fa", "verifier"]
    assert result["decision"] == "contradiction" and result["alignment"][dissent]["issue"] == "relation"
    calls.clear()
    with decision_mode("bastion"), patch.object(fact_review, "_call", side_effect=ballot):
        result = fact_review.check(None, "owner", task, "check", candidates, "", "")
    assert calls == ["verifier", "fa"] and result["fact_decision"] == "no"
    if dissent == "verifier":
        assert result["decision"] == "different" and result["arbitration"]["verifier"]["issue"] == "relation"
    else:
        assert result["decision"] == "contradiction" and result["alignment"]["fa"]["issue"] == "relation"


@pytest.mark.parametrize("target", ["gain output ratio", "output loss proportion", "output gain date", "output gain forecast proportion"])
def test_different_roles_and_qualifiers_never_pass_a_unit_comparison(target):
    item = deepcopy(_OBSERVATION)
    item["claim"].update(goal="identify " + target, relation="turbine to " + target)
    assert not select([item], _AMOUNT, _QUERY)[1]
