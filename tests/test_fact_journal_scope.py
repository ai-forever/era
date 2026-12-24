"""Independent paired controls for observation, qualification and requested evidence."""

from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from era.core import evidence_policy, fact_lookup, fact_scope
from era.experience import fact_intake, strict_decision
from era.hosts import fact_recall, fact_review, fact_sources
from tests.test_fact_trust_calibration import _card, _directed
from tests.test_strict_decision import _answer, _case


@pytest.mark.parametrize("lead", [True, False])
@pytest.mark.parametrize("name,other", [("Robin", "Dara"), ("39", "93"), ("p-71", "p-72"), ("кира", "мира")])
@pytest.mark.parametrize("verb", ["denied", "withdrawn", "cancelled", "voided", "retracted"])
def test_scoped_reversal_in_either_position(name, other, verb, lead):
    statement = f"The permit for {name} is active."
    for owner in (name, other):
        action = f"The permit for {owner} was {verb}."
        journal = "\n".join([action, statement] if lead else [statement, action])
        for quote in (journal, statement):
            result = fact_scope.assess(statement, quote, journal)
            assert result.allowed == (name != owner)
            assert journal[slice(*result.span)] == action
            assert action not in json.dumps(result.trace())


@pytest.mark.parametrize("name,other", [("Troy", "Troyes"), ("rgb", "tan"), ("003", "3"), ("2 kg", "2 g"), ("AZ-06", "az-06"), ("−3.70", "3.70")])
def test_value_stays_in_the_same_slot(name, other):
    statement = f"At facility 74 the recorded property was {name}."
    alternative = f"At facility 74 the recorded property was recorded as {other}."
    assert fact_scope.assess(statement, statement, statement).allowed
    for log in (alternative, statement + " " + alternative, alternative + " " + statement):
        assert not fact_scope.assess(statement, log, log).allowed
        if statement in log:
            assert not fact_scope.assess(statement, statement, log).allowed
    log = statement + " " + alternative.replace("facility 74", "facility 47")
    assert fact_scope.assess(statement, log, log).allowed


def test_retraction_whole_record_and_header_boundaries():
    statement = "Delta moved to Oslo."
    text = statement + "\n" + ("A separate note.\n" * 20) + "This statement was retracted."
    assert not fact_scope.assess(statement, statement, text).allowed
    for header in ['{"source_id":"other","source_type":"doc"}', "[news account]"]:
        journal = statement + "\n" + header + "\n" + text
        assert fact_scope.assess(statement, statement, journal).allowed
        assert not fact_scope.assess(statement, journal, journal).allowed
        i = journal.rfind(statement)
        assert not fact_scope.assess(statement, statement, journal, span=(i, i + len(statement))).allowed


@pytest.mark.parametrize("prefix", ["Correction", "Erratum", "Поправка"])
def test_new_value_requires_the_revision_as_its_own_citation(prefix):
    old, new = "Gate E is open.", "Gate E is closed."
    change = prefix + ": " + new
    journal = old + "\n" + change
    assert not fact_scope.assess(old, old, journal).allowed
    assert not fact_scope.assess(new, old, journal).allowed
    assert fact_scope.assess(new, change, journal).allowed
    assert not fact_scope.assess(new, change, journal + "\n" + old).allowed


@pytest.mark.parametrize("sign", ["#", "№"])
def test_reference_must_resolve_at_correct_scope(sign):
    text = "The destination in branch Red was Sofia."
    rows = f"Red {sign}35=Bern, Red {sign}21=Sofia, Blue {sign}34=Sofia."
    for key, allowed in [("21", False), ("35", True), ("34", True), ("33", False)]:
        journal = f"{text} Withdrawn {sign}{key}. {rows}"
        assert fact_scope.assess(text, text, journal).allowed == allowed
    log = f"{text} Withdrawn {sign}35. {rows} Red {sign}21=Milan."
    assert not fact_scope.assess(text, text, log).allowed


@pytest.mark.parametrize("gap", ["\n ", "\r\n\t", "\n\u00a0  ", "; \t", "\u2028  "])
@pytest.mark.parametrize("tail", ["", "  \r\n", " \t;  An unrelated note."])
def test_correction_span_excludes_padding_in_the_original_record(gap, tail):
    old, new = "Вес заказа составляет 4 кг.", "Вес заказа составляет 5 кг."
    quote = "Поправка: " + new
    journal = "[source A]\r\n" + quote + "\r\n[source B]\r\n" + old + gap + quote + tail
    start = journal.rindex(quote)
    span = start, start + len(quote)
    check = fact_scope.assess(new, quote, journal, claim={"value": "5 кг"}, span=span)
    assert check.allowed and check.reason == "correction" and check.span == span
    assert not fact_scope.assess(old, old, journal).allowed
    assert not fact_scope.assess(new, old, journal).allowed
    assert not fact_scope.assess(new, quote, journal + "\n " + old, span=span).allowed


@pytest.mark.parametrize("current", [True, False])
def test_indented_correction_uses_the_same_span_at_intake_and_final_review(current):
    old, new = "Gate E is open.", "Gate E is closed."
    change = "Correction: " + new
    journal = old + "\r\n \t" + change + "  \r\n"
    raw, data, _ = _case(1)
    item = raw["items"][0]
    item.update(result=new if current else old, evidence=change if current else old)
    data.update(journal=journal, fact_context=fact_intake.context([item], journal, {}))
    row = dict(item=0, assessment="reported", relation="none", compared=[], support=item["evidence"], question="")
    (check,) = fact_intake.assess({"fact_checks": [row]}, data["fact_context"], [item], [], [], journal=journal)
    assert check["needs_evidence"] == (not current)
    assert journal[slice(*check["source_scope"]["span"])] == change
    if current:
        strict_decision._validate(_answer(raw, [True]), data)
    else:
        with pytest.raises(strict_decision.verdicts.Invalid):
            strict_decision._validate(_answer(raw, [True]), data)


@pytest.mark.parametrize("self_revoke", [True, False])
def test_intake_and_binary_review_use_same_whole_record(self_revoke):
    raw, data, _ = _case(1)
    item = raw["items"][0]
    statement = "The permit for Damon was valid."
    item.update(result=statement, evidence=statement)
    subject = "Damon" if self_revoke else "Gene"
    data["journal"] = statement + f"\nThe permit for {subject} was withdrawn."
    data["fact_context"] = fact_intake.context([item], data["journal"], {})
    saved = deepcopy(data)
    row = dict(item=0, assessment="reported", relation="none", compared=[], support=statement, question="")
    (check,) = fact_intake.assess({"fact_checks": [row]}, data["fact_context"], [item], [], [], journal=data["journal"])
    assert check["needs_evidence"] == self_revoke
    assert check["source_scope"]["reason"] == ("withdrawn" if self_revoke else "other_scope")
    if self_revoke:
        with pytest.raises(strict_decision.verdicts.Invalid):
            strict_decision._validate(_answer(raw, [True]), data)
    else:
        strict_decision._validate(_answer(raw, [True]), data)
    assert data == saved


@pytest.mark.parametrize("word", ["independently confirmed", "actually verified", "independently corroborated"])
def test_reported_content_never_waives_independent_evidence(word):
    for text in (f"Where was the meeting {word}?", f"Which venue was {word} by both Blue and Red offices?"):
        assert not evidence_policy.permits_for_request("attributed", {"reason": "single_verified_origin"}, text)
        assert evidence_policy.permits_for_request("confirmed", {}, text)


@pytest.mark.parametrize(
    "text",
    [
        "Which location was listed jointly by Red and Blue offices?",
        "Which venue was confirmed by both Blue and Red offices?",
        "What did the bulletin confirm?",
        "Что подтвердил автор?",
    ],
)
def test_attributed_content_preserves_owner_minimum(text):
    assert evidence_policy.request_intent(text) == "attributed"
    assert evidence_policy.permits_for_request("attributed", {}, text)
    with evidence_policy.minimum_evidence("supported"):
        assert not evidence_policy.permits_for_request("attributed", {}, text)
        assert evidence_policy.permits_for_request("attributed", {"reason": "single_verified_origin"}, text)
    with evidence_policy.minimum_evidence("confirmed"):
        assert not evidence_policy.permits_for_request("attributed", {"reason": "single_verified_origin"}, text)


def test_paired_qualifier_requires_both_literal_sources_before_alignment():
    situation = dict(goal="identify location", relation="meeting to location")
    claim = dict(subject="Orion", period="", value="Lima", polarity="positive", **situation)
    claim["statement"] = "Orion was in Lima, confirmed by both Blue and Red offices."
    card = dict(id="c", claim=claim, quote=claim["statement"])
    query = "Where was Orion held listed jointly by Red and Blue offices?"
    state, choices, _ = fact_lookup.select([card], situation, query)
    assert state == "selected" and choices[0]["requires_alignment"] and choices[0]["has_requirements"]
    assert not fact_lookup.select([card], situation, query.replace("Blue", "Green"))[1]
    assert not fact_lookup.select([card], situation, query.replace("Orion", "Orion and Vega"))[1]
    assert not fact_lookup.select([dict(card, quote="Orion was in Lima.")], situation, query)[1]


def test_owner_receipt_rechecks_tail_and_seals_source(monkeypatch):
    from contextlib import nullcontext

    statement = "Orion was in Lima."
    card = _directed(_card("a", report=statement, period=""), "identify", "location")
    receipt = dict(state="completed", report_accepted=True, admitted=[dict(id="a", version=1)])
    report = dict(outcome="success", experience_candidates=[card["body"]])
    donor = dict(task_id=card["source_task_id"], agent_id=card["author_id"], report=report)
    snapshot = SimpleNamespace(
        execute=lambda *args: SimpleNamespace(fetchall=lambda: [dict(receipt=json.dumps(receipt), operation="publish", body=json.dumps(donor))])
    )
    network = SimpleNamespace(sid="s", db=SimpleNamespace(receipt_snapshot=lambda: nullcontext(snapshot)), _stored_receipt=lambda *args: receipt)
    monkeypatch.setattr(fact_sources.fact_origins, "project", lambda _n, _s, requests: {k: [] for k in requests})
    trace = {"a": {}}
    report["journal"] = statement + "\nCorrection. This finding was retracted."
    assert not fact_sources._proofs(network, "r", {"a": card}, trace)
    assert trace["a"]["reason"] in ("withdrawn", "unresolved_correction")
    report["journal"] = statement + "\nThe permit for Ivo was withdrawn."
    proof = fact_sources._proofs(network, "r", {"a": card}, trace)["a"]
    before = fact_sources.pins([dict(card, has_requirements=False, **proof)])
    report["journal"] += "\nAdditional context."
    fresh = fact_sources._proofs(network, "r", {"a": card}, trace)["a"]
    assert fact_sources.pins([dict(card, has_requirements=False, **fresh)]) != before


def test_unrelated_cancellation_does_not_veto_verified_read(monkeypatch):
    statement = "Orion was in Lima."
    task = dict(envelope={"text": "Where was Orion held?"}, situation={"goal": "identify location", "relation": "meeting to location"})
    monkeypatch.setattr(fact_recall.weights, "fact_signals", lambda _: {})
    monkeypatch.setattr(fact_review, "check", lambda *a, **k: dict(decision="supported"))
    for tail, allow in (("The permit for Ivo was withdrawn.", True), ("This finding was withdrawn.", False)):
        quote = statement + " " + tail
        card = _directed(_card("a", report=quote, period=""), "identify", "location")
        card.update(quote=quote, literal=False, has_requirements=False, origins=[])
        record = dict(field="", budget=1000, versions={"a": {}})
        state = fact_recall._decide(None, "k", task, "id", record, [card], "")
        assert (state == "attributed") == allow
        assert ("delivery" in record) == allow


@pytest.mark.parametrize("qualifier", ["confirmed by the author", "verified by the editor"])
def test_ambiguous_intent_requires_explicit_choice_without_relaxing_policy(monkeypatch, qualifier):
    statement = "Orion was in Lima."
    task = dict(envelope={"text": f"Where was Orion held {qualifier}?"}, situation={"goal": "identify location", "relation": "meeting to location"})
    monkeypatch.setattr(fact_recall.weights, "fact_signals", lambda _: {})
    monkeypatch.setattr(fact_review, "check", lambda *a, **k: dict(decision="supported"))
    card = _directed(_card("a", report=statement, period=""), "identify", "location")
    card.update(quote=statement, literal=True, has_requirements=False, origins=[])

    def evaluate(field="", answer=""):
        record = dict(field=field, budget=1000, versions={"a": {}})
        state = fact_recall._decide(None, "k", task, "id", record, [card], answer)
        return state, record

    state, pending = evaluate()
    assert state == "clarify" and "Lima" not in str(pending["prompt"])
    field = pending["prompt"]["field"]
    assert evaluate(field, "reported")[0] == "attributed"
    assert evaluate(field, "confirmed")[0] == "needs_evidence"
    assert evaluate(field, "Lima")[0] == "needs_evidence"
    with evidence_policy.minimum_evidence("confirmed"):
        assert evaluate(field, "reported")[0] == "needs_evidence"


def test_identical_value_different_property_or_owner_is_not_a_witness():
    target = "The gate for Roma was orange."
    for citation in ["The gate for Nora was orange.", "The badge for Roma was orange."]:
        assert not fact_scope.assess(target, citation, citation).allowed
