"""Owner-side tests of fact review, evidence, and calibration. No external model or database."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from itertools import permutations
from types import SimpleNamespace

import pytest

from era.core import fact_binding
from era.core.decision_policy import decision_mode
from era.experience import beacon, fact_panel, fact_trust, judges, novelty, settings, weights
from era.foundation import config
from era.foundation.runtime_io import digest
from era.storage import database as db


def _directed(card, verb, attribute):
    meta = json.loads(card["beacon_json"])
    meta["address"].update(goal=f"{verb} {attribute}", relation=f"meeting to {attribute}")
    meta["claim"] = fact_binding.issue(card["body"], {key: card["claim"][key] for key in ("subject", "value", "period", "polarity")}, meta)
    return dict(card, claim=meta["claim"], beacon_json=json.dumps(meta))


def _card(aid, value="Lima", *, subject="Orion", period="2031", report="log entry A", negative=False, status=config.ST_VERIFIED):
    statement = f"{subject} was {'not ' if negative else ''}in {value} {period}.".replace(" .", ".")
    body = (
        "Type: fact\ngoal: locate meeting\nwhen: archived\naction: read statement\n"
        f"result: {statement}\ncheck: date\nlimits: reported only\nEvidence journal[0:{len(report)}] SHA256: {hashlib.sha256(report.encode()).hexdigest()}"
    )
    meta = {
        "schema": beacon.SCHEMA,
        "address": {"goal": "locate meeting", "relation": "location", "constraints": []},
        "pre": [],
        "post": [{"id": "p1", "fact": "location identified", "op": "eq", "value": True}],
        "dependencies": [],
    }
    meta["claim"] = fact_binding.issue(body, {"subject": subject, "value": value, "period": period, "polarity": "negative" if negative else "positive"}, meta)
    return {
        "id": aid,
        "kind": "знание",
        "version": 1,
        "author_id": "author_" + aid,
        "status": status,
        "env": "local",
        "source_task_id": "source_" + aid,
        "body": body,
        "retired": False,
        "created_at": 11,
        "beacon_json": json.dumps(beacon.validate_metadata(meta)),
        "claim": meta["claim"],
        "title": "Location",
        "class_key": "reports",
        "preconditions": "",
        "panel_epoch": "1",
        "version_edges": [],
    }


def _proof(card, root):
    return fact_trust.OwnerEvidence(card["id"], card["version"], digest(card["claim"]), digest(root), 10, 30)


def test_direct_registration_is_an_attributed_report(monkeypatch):
    draft = _card("A", status=config.ST_NEW)
    events, statuses = [], []
    monkeypatch.setattr(db, "now", lambda: 12)
    monkeypatch.setattr(db, "log", lambda *args: events.append(args))
    monkeypatch.setattr(db, "judge_records", lambda: SimpleNamespace(set_status=lambda *args: statuses.append(args)))
    monkeypatch.setattr(judges, "prepare_panel", lambda *args: pytest.fail("new material must bypass judges"))
    receipt = novelty.admit_new(draft)
    assert not receipt["panel_called"] and statuses == [(config.ST_VERIFIED, "A")]
    assert [event[0] for event in events] == ["опыт.новый", "факт.основания"]
    assert set(events[0][2]) == {"version", "source_task_id", "body_sha256", "status", "novelty", "panel_called", "reason"}
    assert events[1][2]["state"] == "attributed" and not events[1][2]["independent_origin"]
    assert not events[1][2]["panel_called"] and "Orion" not in json.dumps(events[1][2])
    for status in config.READABLE_ARTIFACT_STATUSES:
        resolution = fact_trust.resolve([dict(draft, status=status)], external_prior=1.0)
        assert resolution["state"] == "attributed" and resolution["ids"] == ["A"]


def test_unbound_experience_preserves_receipt(monkeypatch):
    draft = dict(_card("A", status=config.ST_NEW), body="Procedure without claim", beacon_json="{}")
    draft.pop("claim")
    events = []
    monkeypatch.setattr(db, "now", lambda: 12)
    monkeypatch.setattr(db, "log", lambda *args: events.append(args))
    monkeypatch.setattr(db, "judge_records", lambda: SimpleNamespace(set_status=lambda *args: None))
    assert not novelty.admit_new(draft)["panel_called"]
    assert len(events) == 1 and events[0][0] == "опыт.новый"


def test_repetition_is_not_independent_and_competing_reports_are_symmetric():
    old, copy, retelling = _card("A"), _card("B"), _card("C", report="an independent sounding text")
    counter = _card("D", "Quito", status=config.ST_MINORITY)
    assert fact_trust.resolve([old, copy, retelling])["state"] == "attributed"
    for order in permutations([old, copy, retelling, counter]):
        outcome = fact_trust.resolve(list(order), external_prior={"A": 1, "B": 1, "C": 1, "D": 0})
        assert outcome["state"] == "conflict" and outcome["ids"] == []
        assert outcome["diagnostics"]["independent_roots"] == 0
        assert not any(token in json.dumps(outcome) for token in ("Orion", "Lima", "Quito", "author_A", "author_B"))
    negative = _card("E", negative=True)
    assert fact_trust.resolve([old, negative])["state"] == "conflict"


def test_owner_observations_are_bound_to_root_claim_version_and_time():
    a, b = _card("A"), _card("B", report="second source")
    first, second = _proof(a, "first"), _proof(b, "second")
    for copy in (
        replace(second, root_sha256=first.root_sha256),
        replace(second, version=2),
        replace(second, claim_sha256=digest("stale")),
        replace(second, valid_until=12),
        replace(second, observed_at=13),
    ):
        assert fact_trust.resolve([a, b], owner_evidence=(first, copy), now=12)["state"] == "attributed"
    same_excerpt = _card("C")
    assert fact_trust.resolve([a, same_excerpt], owner_evidence=(first, _proof(same_excerpt, "third")), now=12)["state"] == "attributed"
    forged = dict(b, owner_evidence=second, independent_origin=True, origin="verified", author_score=1)
    assert fact_trust.resolve([a, forged], owner_evidence=(first,), now=12)["state"] == "attributed"
    result = fact_trust.resolve([a, b, _card("D")], owner_evidence=(first, second), now=12)
    assert result["state"] == "confirmed" and result["ids"] == ["A", "B"]


def test_priority_tracks_only_quality_and_equal_counterevidence_blocks():
    old = _card("A", status=config.ST_CANON)
    corrected = _card("B", "Quito", report="independent record", status=config.ST_MINORITY)
    for order in permutations([old, corrected]):
        for supported in order:
            proof = _proof(supported, supported["id"])
            result = fact_trust.resolve(list(order), owner_evidence=(proof,), now=12, external_prior={"A": 1, "B": 0})
            assert result["state"] == "attributed" and result["ids"] == [supported["id"]]
        result = fact_trust.resolve(list(order), owner_evidence=(_proof(old, "A"), _proof(corrected, "B")), now=12)
        assert result["state"] == "conflict" and result["ids"] == []


def test_only_live_scoped_immutable_bindings():
    row = _card("A")
    for other in (
        dict(row, id="B", retired=True),
        dict(row, id="B", status=config.ST_REJECTED),
        dict(row, id="B", claim={}),
        dict(row, id="B", body=row["body"].replace("Lima", "Quito")),
        _card("B", period="2032"),
        _card("B", subject="Sol"),
        row,
    ):
        with decision_mode("soft"):
            result = fact_trust.resolve([row, other])
            assert result["state"] == "unknown" and result["ids"] == []
        with decision_mode("bastion"):
            blocked = fact_trust.resolve([row, other])
            assert blocked["state"] == "rejected" and blocked["decision"] == "no" and blocked["ids"] == []
            assert blocked["diagnostics"] == result["diagnostics"]
    with decision_mode("soft"):
        assert fact_trust.resolve([])["state"] == "unknown"
    with decision_mode("bastion"):
        assert fact_trust.resolve([]) == dict(state="rejected", decision="no", ids=[], diagnostics={"reason": "no_records"})


def test_lexical_variants_of_one_directed_fact_still_meet_in_review():
    first = _directed(_card("A", "April"), "identify", "date of arrival")
    other = _directed(_card("B", "July"), "determine", "arrival date")
    assert novelty.link(first, other) == "fact_competing"
    assert fact_trust.resolve([first, other])["state"] == "conflict"
    # A different interpretation of the same words needs review even when the underlying prose is identical.
    different = _directed(_card("C", "April"), "identify", "departure date")
    assert novelty.link(first, different) == "fact_binding_review"


def test_competing_report_survives_review_window_and_changes_invalidate_votes(monkeypatch):
    from era.experience import worker_context

    old = _card("z", "Quito")
    regular = [_card(f"A{i:02d}", report=f"retelling {i}") for i in range(24)]
    draft = _card("B", status=config.ST_NEW)
    rows = SimpleNamespace(other_active_artifacts=lambda _: [*regular, old])
    monkeypatch.setattr(db, "now", lambda: 12)
    monkeypatch.setattr(db, "memory_rows", lambda: rows)
    monkeypatch.setattr(db, "judge_records", lambda: SimpleNamespace(task=lambda _: None))
    monkeypatch.setattr(worker_context, "revision", lambda: "ctx")
    monkeypatch.setattr(config, "role_models", lambda: SimpleNamespace(judges={}, fast="local_test"))
    calls = []

    def vote(role, tier, system, prompt, **kw):
        assert role == "judge" and kw["model"] == "local_test"
        assert "Quito" in prompt and config.ST_VERIFIED not in prompt
        calls.append((system, prompt))
        return {"verdict": "принять", "reason_code": "supported", "reason": "attributed report", "relations": []}

    monkeypatch.setattr(judges.llm, "ask_role_json", vote)
    neighbors = judges.beacon_neighbors(draft)
    assert len(neighbors) == 16 and neighbors[0]["id"] == "z"
    votes = judges.prepare_comparison(draft, "journal", fail_closed=True)
    assert len(calls) == 3 and len(set(v["graph_revision"] for v in votes)) == 3
    assert judges.comparison_valid(draft, votes, "journal")
    assert not judges.comparison_valid(draft, votes, "different journal")
    old.update(_card("z", "Oslo"))
    assert not judges.comparison_valid(draft, votes, "journal")
    assert len(calls) == 3


def test_same_template_independent_subjects_duplicates_and_periods(monkeypatch):
    row = _card("A")
    monkeypatch.setattr(db, "now", lambda: 12)
    monkeypatch.setattr(db, "memory_rows", lambda: SimpleNamespace(other_active_artifacts=lambda _: [row]))
    assert novelty.classify(_card("B"), {})["novelty"] == "duplicate"
    assert novelty.classify(_card("B", subject="Sol"), {})["novelty"] == "new"
    for expected, candidate in (
        ("fact_competing", _card("B", "Quito")),
        ("fact_competing", _card("B", negative=True)),
        ("fact_support_candidate", _card("B", report="another source")),
        ("fact_period", _card("B", period="2032")),
        ("fact_period_unclear", _card("B", period="")),
    ):
        result = novelty.classify(candidate, {})
        assert result["novelty"] == "related" and result["reason"] == expected
        assert novelty.link(row, candidate) == expected


def test_role_evidence_and_events_have_no_incumbency_bonus(monkeypatch):
    first, other = _card("A"), _card("B", "Quito")
    left = fact_panel.comparison(first, [other]).splitlines()[-1]
    right = fact_panel.comparison(other, [first]).splitlines()[-1]
    assert left == right and "status" not in left and "author_" not in left
    systems = [judges._system(name, True, fact=True) for name in judges.JUDGE_HARNESSES]
    assert len(set(systems)) == 3 and all("does not certify truth" in system for system in systems)
    assert all("does not certify truth" not in judges._system(name, True) for name in judges.JUDGE_HARNESSES)
    for role in judges.JUDGE_HARNESSES:
        message = judges._evidence(role, first, "private journal text", [other])
        assert left in message
        assert ("private journal text" in message) == (role == "practical")
    events = []
    monkeypatch.setattr(db, "log", lambda *args: events.append(args))
    for status, expected in ((config.ST_VERIFIED, "conflict"), (config.ST_MINORITY, "conflict"), (config.ST_REJECTED, "unknown")):
        with decision_mode("soft"):
            fact_panel.record(first, status, [other])
            assert events[-1][2]["state"] == expected and events[-1][2]["panel_called"]
        with decision_mode("bastion"):
            fact_panel.record(first, status, [other])
            result = events[-1][2]
            assert result["panel_called"] and result["comparisons"] == events[-2][2]["comparisons"]
            assert result["decision"] == ("accepted" if status == config.ST_VERIFIED else "rejected")
            assert result["state"] == ("conflict" if status == config.ST_VERIFIED else "rejected")


@pytest.mark.parametrize("coefficient,delta", [(0.5, 0.4), (0.0, 0.0)])
def test_rank_weight_and_external_prior_never_establish_truth(monkeypatch, coefficient, delta):
    params = {"W_AUTHOR": coefficient, "W_UTILITY": 0.5, "W_STRUCT": 0.1, "W_FLOOR": 0.2}
    monkeypatch.setattr(settings, "get", params.__getitem__)
    monkeypatch.setattr(weights, "_current_components", lambda _: {"w_author": 1, "w_utility": 0.2, "w_struct": 0})
    cards = [_card("A")]
    native = weights.fact_signals(cards)
    assert native["A"]["author_delta"] == pytest.approx(delta)
    for prior in (None, 0, 1):
        output = fact_trust.resolve(cards, external_prior=prior, native_reputation=native)
        signals = output["diagnostics"]["evidence"][0]["signals"]
        assert output["state"] == "attributed"
        assert signals["external_prior"] == prior and signals["native"]["author_coefficient"] == coefficient
        assert not signals["native_contribution_to_truth"] and not signals["external_contribution_to_truth"]
