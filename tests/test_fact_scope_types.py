"""An address names an object kind. Identity and selectors remain in the evidence."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from era.core import fact_binding, worker_report
from era.experience import memory_typing, work_order
from era.experience.fact_address_repair import TYPING_SCOPE
from era.hosts import fact_shared_review
from tests.test_citation_contracts import _item


_STATEMENT = "At Firport the registration number for the latest surviving Alpine edition of the Winter canal lock was R72"
_RECORD = _STATEMENT + ". The clerk logged R72 after the annual inspection."
_QUERY = "For the canal lock at Firport, find the registration number on the latest valid Winter Alpine edition."


def _typed(monkeypatch, kind):
    item = dict(_item(), result=_STATEMENT, evidence=_RECORD)
    (body,) = worker_report.proposals(dict(context_id="ctx", items=[item]), "ctx", _RECORD)
    address = dict(goal="identify registration number", relation=kind + " to registration number", constraints=[])
    proposal = dict(
        kind="знание",
        title="Entry",
        pre=[],
        preconditions="",
        subnet="registry",
        topic="registry",
        beacon=dict(schema="beacon-v1", address=address, pre=[], dependencies=[], post=[dict(id="entry", fact="number", op="eq", value="R72")]),
        claim=dict(subject="Firport", period="Winter", value="R72", polarity="positive"),
    )
    store = SimpleNamespace(active_artifacts=lambda: [], subnet_labels=lambda _: [])
    monkeypatch.setattr(memory_typing.db, "memory_rows", lambda: store)
    monkeypatch.setattr(memory_typing, "_typify_runtime_context", lambda _: ([], {}))
    sent = []

    def fixture(role, tier, system, user, **options):
        assert role == "fa" and options["response_format"]["json_schema"]["name"] == "era_fact_typing_v1"
        assert TYPING_SCOPE in system and _STATEMENT in user
        sent.append(system)
        return deepcopy(proposal)

    monkeypatch.setattr(memory_typing.llm, "ask_role_json", fixture)
    result = memory_typing.typify(body, "record", "shelf", strict_beacon=True)
    assert len(sent) == 1
    assert result["body"] == body and fact_binding.binds_journal(body, _RECORD)
    assert result["beacon"]["address"] == address
    claim = fact_binding.bound(result, result["beacon"])
    assert claim["statement"] == _STATEMENT
    assert all(claim[k] == v for k, v in proposal["claim"].items())
    return claim


def test_instructions_distinguish_reported_object_and_document_owner():
    with work_order.owner_request(_QUERY, observation_lookup=True):
        reading = work_order.fact_instructions(_QUERY)
    compact = " ".join(reading.split())
    assert "site's kind" in TYPING_SCOPE
    assert "common noun phrase naming the kind of entity" in compact
    assert "Keep compound nouns intact" in compact
    assert "Do not prefix or append a generic category word absent from the question" in compact
    assert "document itself" in reading and "document itself" in TYPING_SCOPE
    assert "claim.subject" in TYPING_SCOPE and "beacon.address.relation" in TYPING_SCOPE


@pytest.mark.parametrize("kind, eligible", [("canal lock", True), ("surviving edition", False)])
def test_qualified_source_and_unchanged_review_filters(monkeypatch, kind, eligible):
    # Fixed encodings test the boundary, not the probability of either model response.
    claim = _typed(monkeypatch, kind)
    assert fact_shared_review._matches(_QUERY, claim, _RECORD) is eligible
    for term, replacement in (("Firport", "Firpark"), ("Winter", "Summer"), ("canal lock", "canal bridge"), ("Alpine", "Valley")):
        assert not fact_shared_review._matches(_QUERY.replace(term, replacement), claim, _RECORD)
    assert not fact_shared_review._matches(_QUERY, claim, _RECORD.replace("R72", "R73"))


def test_temporal_extraction_keeps_original_spans_and_repeated_ordinals():
    value = "Winter inspection three followed the third visit in Winter. First noted in May."
    facts = fact_shared_review._temporal_mentions(value)
    assert [(q["word"], q["number"]) for q in facts["order_words"]] == [("three", "3"), ("third", "3"), ("First", "1")]
    assert [q["word"] for q in facts["calendar_words"]] == ["Winter", "Winter", "May"]
    assert all(value.startswith(v["word"], v["start"]) for rows in facts.values() for v in rows)


def test_matching_words_alone_never_relax_event_or_calendar_gate():
    s = "At Easton the Summer bridge entrance tag at the third inspection was Y81"
    c = dict(statement=s, value="Y81", polarity="positive", goal="identify entrance tag", relation="bridge to entrance tag")
    query = "Which entrance tag did the bridge at Easton have at inspection three in Summer?"
    assert fact_shared_review._matches(query, c, s + ".")
    for a, b in (("Summer", "Autumn"), ("three", "four"), ("three", ""), ("Easton", "Eastom"), ("bridge", "warehouse")):
        assert not fact_shared_review._matches(query.replace(a, b), c, s + ".")
