"""Neutral clarification is not an intent assertion or an authorization."""

import pytest
from era.core.decision_policy import decision_mode, neutral_answer
from era.hosts import fact_review
from tests import test_network_fact_attribution as prior

profile = prior.profile


@pytest.mark.parametrize("word", ["unknown", "UNKNOWN", " Unknown! ", "не знаю", "Неизвестно", "I don't know"])
def test_scoped_absence(word):
    assert neutral_answer(word)
    with decision_mode("soft"):
        assert not neutral_answer(word)
    with decision_mode("bastion"):
        assert neutral_answer(word)
        for refusal in ("decline", "skip", "отказ", "known", "unknown value", "unknown; use an answer"):
            assert not neutral_answer(refusal)
        with decision_mode("soft"):
            assert not neutral_answer(word)


@pytest.mark.parametrize(
    "final,expected",
    [("supported", "supported"), ("clarify", "invalid"), ("insufficient", "insufficient"), ("different", "different"), ("fabricated", "invalid")],
)
def test_no_assumption_or_second_question(monkeypatch, final, expected):
    task = dict(envelope=dict(text=prior._QUERY), situation=dict(goal="identify premiere location", relation="show to premiere location"))
    cards = [dict(id="x", quote=prior._TEXT, claim=dict(statement=prior._TEXT, value="Lima"))]
    calls = []

    def respond(n, k, t, o, system, role, payload, props):
        calls.append(role)
        assert not payload["intent"] and "UNKNOWN" not in str(payload)
        if role == "verifier":
            return dict(decision="supported", issue="none", quote="Lima")
        assert payload["clarification_complete"] and "clarify" not in props["decision"]["enum"]
        return dict(
            decision="supported" if final == "fabricated" else final,
            comparison={"different": "conflict", "clarify": "ambiguous", "insufficient": "unsupported"}.get(final, "equivalent"),
            quote="Wrong" if final == "fabricated" else "Lima" if final == "supported" else "",
            reason="Checked citation.",
        )

    monkeypatch.setattr(fact_review, "_call", respond)
    with decision_mode("strict"):
        assert fact_review.check(None, "k", task, "id", cards, "intent", "UNKNOWN")["decision"] == expected
    assert calls == ["verifier", "fa"]


@prior.pytestmark
def test_neutral_period_keeps_explicit_scope(profile, monkeypatch):
    net, aid, history, _ = prior._seed(profile, monkeypatch, "2021")
    original = fact_review._call

    def answer(n, k, t, oid, system, role, payload, props):
        if system.startswith("ERA_FACT_ARBITRATION_V1"):
            assert payload["clarification_complete"] and payload["intent"] == {} and role == "fa"
            return dict(decision="supported", comparison="equivalent", quote="Lima", reason="The statement includes its period.")
        return original(n, k, t, oid, system, role, payload, props)

    monkeypatch.setattr(fact_review, "_call", answer)
    for name, mode, word, ok in (("pinned", "soft", "unknown", True), ("absent", "bastion", "UNKNOWN", True), ("refused", "bastion", "decline", False)):
        with decision_mode(mode):
            scope, _, query, reply = prior.lab._open(net, name, prior._QUERY)
            assert net.owner.memory_mode == "bastion" and reply["clarification"]["field"] == "period"
            req = dict(scope, action="answer_clarification", clarification_id=reply["clarification"]["clarification_id"], answer=word)
            actual = net.dispatch("client", req)
            assert bool(actual["advisories"]) == ok and not actual.get("clarification")
            assert actual == net.dispatch("client", query) == net.dispatch("client", req)
            if ok:
                assert actual["advisories"][0]["id"] == aid and "2021" in actual["advisories"][0]["body"]
            else:
                assert actual["fact_status"] == "declined"
