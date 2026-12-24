"""A change links two observed values. A replacement clause does not prove a claim by itself."""

import pytest

from era.core.fact_scope import assess
from era.experience import strict_decision, fact_intake

_OLD = "Original ledger at Beacon recorded Q21 for the south gate."
_NEW = "At Beacon the key for the south gate on the updated ledger was Q32."
_EDGE = "The final ledger replaced original Q21 with Q32."


@pytest.mark.parametrize("full", [True, False])
@pytest.mark.parametrize("link", ["with", "by"])
def test_witnessed_change_is_consistent_across_checks(link, full):
    edge = _EDGE.replace("with", link)
    source = " ".join((_OLD, _NEW, edge))
    citation = source if full else _NEW
    choice = assess(_NEW, citation, source)
    assert choice.allowed and choice.reason == "replacement" and source[slice(*choice.span)] == edge
    assert assess(_NEW, citation, source, claim={"value": "Q32"}).allowed
    assert not assess(_NEW.replace("Q32", "Q21"), citation, source).allowed
    item = dict(type="fact", result=_NEW, evidence=citation)
    ctx = fact_intake.context([item], source, {})
    row = dict(item=0, assessment="reported", relation="none", compared=[], support=citation, question="")
    (check,) = fact_intake.assess({"fact_checks": [row]}, ctx, [item], [], [], journal=source)
    assert check["source_scope"] == choice.trace() and not check["needs_evidence"]
    data = dict(required_issues=[{}], journal=source, fact_context=ctx, positive_experience=dict(items=[item]))
    vote = dict(item=0, decision="accept", quote=citation, reason="attributed", basis="Traceable revision.", relation="none", compared=[])
    strict_decision._validate({"decisions": [vote]}, data)


@pytest.mark.parametrize(
    "sentence",
    [
        "Q32 replaced Q21.",
        "Q21 was replaced with Q32.",
        "Q21 was replaced by Q32.",
        "Q21 заменён на Q32.",
        "Q32 заменил Q21.",
    ],
)
def test_direction_with_the_same_property_and_explicit_values(sentence):
    prior = "Gate key was Q21."
    revised = "Gate key was Q32."
    source = " ".join([prior, sentence, revised])
    assert assess(revised, revised, source).allowed
    assert not assess(prior, prior, source).allowed
    assert not assess(revised, prior, source).allowed
    assert not assess(revised, revised, source.replace("Gate key was Q21", "Card key was Q21")).allowed


@pytest.mark.parametrize(
    "prior,edge",
    [
        ("", _EDGE),
        (_OLD.replace("Beacon", "East"), _EDGE),
        (_OLD.replace("south", "north"), _EDGE),
        (_OLD, _EDGE.replace("ledger", "board")),
        (_OLD, _EDGE.replace("Q21", "q21")),
        (_OLD, _EDGE.replace("Q32", "q32")),
        (_OLD, _EDGE.replace("Q32", "Q032")),
        (_OLD, _EDGE.replace("Q32", "Q21")),
        (_OLD, _EDGE.replace("Q21", "Q77")),
        (_OLD, _EDGE + " Another change replaced Q32 with Q77."),
        (_OLD, _EDGE + " This finding was retracted."),
        (_OLD, _EDGE + " " + _NEW.replace("Q32", "Q21")),
        (_OLD + "\n[report other]\n", _EDGE),
        (_OLD, "The final ledger might have replaced Q21 with Q32."),
    ],
)
def test_changed_entity_edge_or_competitor_remains_unresolved(prior, edge):
    source = " ".join([prior, _NEW, edge])
    assert not assess(_NEW, _NEW, source).allowed
