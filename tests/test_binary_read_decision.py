"""Binary strict delivery is decided after the last question and checked on every replay."""

from types import SimpleNamespace

import pytest

from era.core.decision_policy import decision_mode
from era.core.evidence_policy import minimum_evidence
from era.hosts import fact_recall as reader, fact_review
from tests.test_fact_trust_calibration import _card, _directed

_TASK = dict(envelope={"text": "Where was Orion held?"}, situation={"goal": "identify location", "relation": "meeting to location"})


def _candidate():
    quote = "Orion was in Lima 2031."
    card = _directed(_card("card-a", report=quote), "identify", "location")
    return dict(card, literal=True, quote=quote, origins=[], has_requirements=False)


def _answer(field="", answer=""):
    cards = [_candidate()]
    record = dict(field=field, budget=4000, versions={"card-a": {}})
    record["status"] = reader._decide(None, "k", _TASK, "id", record, cards, answer)
    reader._conclude(record, record)
    reply = {"advisories": []}
    reader._attach(reply, record, cards)
    return reply, record


@pytest.mark.parametrize(
    "decision,comparison,quote,expected",
    [
        ("yes", "equivalent", "Lima", "yes"),
        ("yes", "equivalent", "Quito", "no"),
        ("no", "unsupported", "", "no"),
        ("no", "conflict", "", "no"),
        ("no", "ambiguous", "", "no"),
        ("no", "equivalent", "Lima", "no"),
        ("unknown", "unsupported", "", "no"),
    ],
)
def test_last_turn_is_binary(monkeypatch, decision, comparison, quote, expected):
    calls = []

    def vote(net, key, task, oid, system, role, data, props):
        assert props["decision"]["enum"] == ["yes", "no"]
        calls.append(role)
        if system.startswith("ERA_FACT_QUESTION"):
            return dict(decision="yes", anchor="Orion")
        assert data["intent"] == {} and "UNKNOWN" not in str(data)
        if role == "verifier":
            return dict(decision="no", issue="relation", quote="Orion")
        assert data["clarification_complete"] and "ambiguous" not in props["comparison"]["enum"]
        return dict(decision=decision, comparison=comparison, quote=quote, reason="Checked against the actual observation.")

    monkeypatch.setattr(reader.weights, "fact_signals", lambda _: {})
    monkeypatch.setattr(fact_review, "_call", vote)
    with decision_mode("strict"):
        first, pending = _answer()
        assert first["clarification"]["field"] == "period" and "fact_decision" not in first and "fact_decision" not in pending
        reply, record = _answer("period", "UNKNOWN")
        assert calls == ["fa", "verifier", "fa"]
        assert "clarification" not in reply
        assert reply["fact_decision"] == record["fact_decision"] == record["review"]["fact_decision"] == expected
        assert record["review"]["arbitration"]["verifier"]["fact_decision"] == "no"
        assert bool(reply["advisories"]) == (expected == "yes")
        if expected == "no":
            assert reply["fact_reason"] and "Lima" not in str(reply)
        with minimum_evidence("confirmed"):
            replay = {"advisories": []}
            reader._attach(replay, record, [_candidate()])
            assert replay["fact_decision"] == "no" and replay["fact_reason"] and not replay["advisories"]


@pytest.mark.parametrize("decision,issue", [("no", "restriction"), ("unknown", "evidence"), ("yes", "source"), ("no", "none")])
def test_bad_or_restricted_verifier_cannot_be_overruled(monkeypatch, decision, issue):
    def vote(net, key, task, oid, system, role, data, props):
        assert role == "verifier"
        return dict(decision=decision, issue=issue, quote="Lima")

    monkeypatch.setattr(reader.weights, "fact_signals", lambda _: {})
    monkeypatch.setattr(fact_review, "_call", vote)
    with decision_mode("strict"):
        reply, record = _answer("period", "UNKNOWN")
    assert reply["fact_decision"] == record["fact_decision"] == "no" and not reply["advisories"]
    assert reply["fact_reason"] in {"restricted", "unverified_review"}


@pytest.mark.parametrize("mode", ["soft", "strict"])
def test_empty_memory_and_no_genuine_evidence(monkeypatch, mode):
    owner = SimpleNamespace(namespace="local", sid="s")
    task = dict(_TASK, agent_id="a", task_id="t", situation=dict(_TASK["situation"], encoding_evidence={"validated": True}))
    monkeypatch.setattr(reader, "_active", lambda *args: True)
    monkeypatch.setattr(reader, "_event", lambda *args: None)
    monkeypatch.setattr(reader.fact_sources, "collect", lambda *args: ([], {}))
    monkeypatch.setattr(fact_review, "_call", lambda *args: pytest.fail("unwanted role call"))
    with decision_mode(mode):
        reply = dict(borrow_id="bid", advisories=[])
        reader.enrich(owner, "k", task, {}, reply, 4096)
        declined, _ = _answer("period", "decline")
        if mode == "soft":
            assert "fact_decision" not in reply and "fact_decision" not in declined
        else:
            assert reply["fact_decision"] == "no" and reply["fact_reason"] == "no_matching_evidence"
            assert declined["fact_decision"] == "no" and declined["fact_reason"] == "declined"
