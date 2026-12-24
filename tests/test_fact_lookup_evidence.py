"""Independent reader and evidence controls."""

import pytest

from era.core import fact_binding, fact_lookup
from era.core.decision_policy import decision_mode
from era.hosts import fact_review


@pytest.mark.parametrize(
    "text",
    [
        "Where did Orion premiere if the event was cancelled?",
        "Where did orion ii premiere?",
        "Where did New Orion premiere?",
        "Где состоялась премьера Orion в декабре?",
        "Where did Orion premiere using independent reports?",
        "Where did Orion premiere with the approval withdrawn?",
        "Where did Orion premiere in 2016?",
        "Where did Lyra premiere?",
        "Where did Orion not premiere?",
    ],
)
def test_do_not_collapse_unknown_qualifiers(text):
    pair = dict(goal="identify premiere location", relation="show to premiere location")
    card = dict(id="c", claim=dict(pair, subject="Orion", period="", polarity="positive"))
    state, chosen, _ = fact_lookup.select([card], pair, text)
    assert state != "selected" and not chosen


def test_clipped_and_denied_sentences():
    claim = "Delta moved to Oslo."
    for prefix in ("It is false that ", "It was once said that ", "Не подтверждено, что "):
        text = prefix + claim
        assert fact_binding.citation_quality(text, (len(prefix), len(text)), claim) == "clipped"
        assert fact_binding.citation_quality(text, (0, len(text)), claim) == "review"
    for prefix in ("[news bulletin] ", ""):
        text = prefix + claim
        assert fact_binding.citation_quality(text, (len(prefix), len(text)), claim) == "literal"
    assert fact_binding.explicit_denial("They did not move to Oslo.")


@pytest.mark.parametrize("value", [2021, "2021", [2021]])
def test_answer_as_prerequisite_rejected(value):
    from era.core import worker_report

    result = "Delta moved in 2021"
    item = dict(
        type="fact",
        status="observed_success",
        goal="Record move",
        when="During migration",
        action="Read an account",
        result=result,
        check="The record is dated",
        limits="Just this move",
        evidence=result,
    )
    (body,) = worker_report.proposals(dict(context_id="x", items=[item]), "x", result)
    draft = dict(subject="Delta", value="2021", period="", polarity="positive")
    meta = dict(
        address=dict(goal="identify relocation year", relation="company to relocation year", constraints=[]),
        pre=[dict(fact="relocation year", op="eq", value=value)],
    )
    with pytest.raises(ValueError, match="fact_prerequisite"):
        fact_binding.issue(body, draft, meta)


@pytest.mark.parametrize("quote", ["?", "Orion", "Madrid", " "])
def test_supported_must_cite_the_answer_in_the_authorized_source(monkeypatch, quote):
    monkeypatch.setattr(fact_review, "_call", lambda *a: dict(decision="supported", issue="none", quote=quote))
    cards = [dict(claim=dict(statement="Orion premiered in Lima", value="Lima"), quote="Orion premiered in Lima")]
    task = dict(envelope=dict(text="Where did Orion premiere?"))
    with decision_mode("soft"):
        assert fact_review.check(None, "k", task, "oid", cards, "subject", "Madrid") == {"decision": "invalid"}
    with decision_mode("bastion"):
        assert fact_review.check(None, "k", task, "oid", cards, "subject", "Madrid") == {"decision": "invalid", "fact_decision": "no"}
