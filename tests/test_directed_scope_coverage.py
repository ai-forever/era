"""Reader controls and coverage of directed scope, competition and quotation."""

import pytest

from era.core import decision_policy, fact_lookup, fact_dimensions
from era.hosts import fact_recall, fact_review

_PAIR = dict(goal="identify premiere location", relation="show to premiere location")
_QUERY = "Where did Orion premiere?"
_TASK = dict(envelope=dict(text=_QUERY), situation=_PAIR)


def _card(name="Orion", value="Lima", prop="premiere location"):
    quote = f"{name} premiered in {value}."
    claim = dict(subject=name, value=value, period="", polarity="positive", statement=quote, goal="identify " + prop, relation="show to " + prop)
    return dict(id=name + prop + value, quote=quote, claim=claim)


@pytest.mark.parametrize(
    "text",
    [
        "Where did Orion actually premiere?",
        "Where Was Orion Held?",
        "Где действительно прошла премьера Orion?",
        "Где состоялась премьера «Orion»?",
        "Где прошла премьера Orion?",
        "Where did orion premiere?",
    ],
)
def test_unqualified_query(text):
    item = _card()
    assert fact_lookup.select([item], _PAIR, text)[:2] == ("selected", [item])


@pytest.mark.parametrize("name", ["new Orion", "orion east", "orion-west", "nova-orion", "новый Orion", "Orion летний", "Orion 2"])
@pytest.mark.parametrize("review", [False, True])
def test_no_short_name(name, review):
    text = f"Where did {name} premiere?"
    assert not fact_lookup.select([_card()], _PAIR, text, review_only=review)[1]


def test_full_subject_preferred():
    long = _card(name="New Orion")
    assert fact_lookup.select([_card(), long], _PAIR, "Where did New Orion premiere?")[1] == [long]


@pytest.mark.parametrize("prop,independent", [("director", True), ("premiere venue", False), ("other property", False), ("premiere year", True)])
def test_replay_requires_proof_of_unrelated_attribute(prop, independent):
    assert fact_dimensions.different_property(_card()["claim"], _card(prop=prop)["claim"]) is independent


@pytest.mark.parametrize("answer", ["DECLINE", "SKIP!", "отказ.", "Я отказываюсь…"])
@pytest.mark.parametrize("mode", ["strict", "soft"])
def test_decline_stops_before_role_calls(answer, mode, monkeypatch):
    monkeypatch.setattr(fact_review, "_call", lambda *args: pytest.fail("unwanted role call"))
    with decision_policy.decision_mode(mode):
        assert fact_recall._decide(None, "k", _TASK, "op", {"field": "intent"}, [_card()], answer) == "declined"
        assert fact_review.check(None, "k", _TASK, "op", [_card()], "subject", answer)["decision"] == "declined"


@pytest.mark.parametrize("answer", [" UNKNOWN. ", "I don’t know!", "НЕ ЗНАЮ…", "Нет ответа?"])
def test_unknown_is_a_complete_message(answer):
    with decision_policy.decision_mode("soft"):
        assert decision_policy.declined(answer)
    with decision_policy.decision_mode("strict"):
        assert decision_policy.neutral_answer(answer) and not decision_policy.declined(answer)
        assert not decision_policy.neutral_answer(answer + " extra")


def test_review_does_not_mix_properties():
    peer = _card(value="2000", prop="launch year")
    peer["claim"]["statement"] = peer["quote"] = "Orion premiered in 2000."
    candidate = _card(prop="debut venue")
    state, items, reasons = fact_lookup.select([peer, candidate], _PAIR, _QUERY, review_only=True)
    assert state == "selected" and [c["id"] for c in items] == [candidate["id"]]
    assert reasons[peer["id"]] == "other_relation"


def test_competing_label_not_ignored():
    peer = _card(value="Oslo", prop="premiere city")
    item = _card()
    assert {c["id"] for c in fact_lookup.select([peer, item], _PAIR, _QUERY)[1]} == {peer["id"], item["id"]}


def test_review_alternative_is_not_a_winning_citation(monkeypatch):
    other = _card(value="Quito")
    winner = _card(value="Rio de Janeiro")
    winner["qualification"] = "The event was postponed."
    second = _card(value="RIO  DE JANEIRO")

    def call(n, k, t, oid, system, role, data, props):
        assert data["claims"][0]["qualification"] == winner["qualification"]
        assert data["alternatives"][0]["citation"] == other["quote"]
        return dict(decision="supported", issue="none", quote="Rio de Janeiro")

    monkeypatch.setattr(fact_review, "_call", call)

    def verdict():
        return fact_review.check(None, "k", _TASK, "id", [winner, second], "", "", alternatives=[other])["decision"]

    assert verdict() == "supported"
    second["quote"] = "Orion premiered in Oslo."
    assert verdict() == "invalid"


@pytest.mark.parametrize("asked,actual", [("USD", "10%"), ("рублях", "5 евро"), ("км", "12 м"), ("kg", "1500 grams")])
def test_explicit_units(asked, actual):
    assert fact_dimensions.unit_mismatch(f"Express in {asked}?", {"value": actual})
