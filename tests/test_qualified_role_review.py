"""Qualified roles are eligible for review, never a direct match."""

from era.core.fact_lookup import select


def test_verified_attribute_requires_second_review():
    question = "What is the weight of the Cedar sample?"
    pair = dict(goal="identify weight", relation="sample to weight")
    claim = dict(
        goal="identify measured weight",
        relation="sample to measured weight",
        subject="Cedar sample",
        value="61 g",
        period="",
        polarity="positive",
        statement="The Cedar sample weighs 61 g.",
    )
    card = dict(id="1", claim=claim, origins=[{}, {}], has_requirements=False)
    state, chosen, _ = select([card], pair, question)
    assert state == "selected" and chosen[0]["requires_alignment"] and chosen[0]["has_requirements"]
    assert not card["has_requirements"]
    for change in (
        dict(origins=[]),
        dict(origins=[{}]),
        dict(claim=dict(claim, polarity="negative")),
        dict(claim=dict(claim, subject="Elm sample")),
        dict(claim=dict(claim, period="2023")),
    ):
        assert select([dict(card, **change)], pair, question)[0] != "selected"
    for query in ("What is the weight of the Cedar sample in 2026?", "What is the price of the Cedar sample?", "What is the weight of the Elm sample?"):
        assert select([card], pair, query)[0] != "selected"
    assert select([card], dict(goal="identify weight", relation="batch to weight"), question)[0] != "selected"
