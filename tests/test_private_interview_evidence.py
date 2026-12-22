"""Keep a private finding separate from the author's next question and publication decision."""

import json

import pytest

from era.experience import fact_intake, fact_dialogue
from era.models import llm


def test_rephrase_an_unsafe_question_without_reevaluating_the_claim(monkeypatch):
    queries = []

    def invoke(role, tier, system, user, **kwargs):
        data = json.loads(user)
        queries.append(data)
        assert role == "fa"
        if len(queries) == 1:
            return dict(check="Was the other venue Lima?")
        assert not data["memory"] and "Lima" not in user
        return dict(check="Which entry distinguishes the two screenings?")

    monkeypatch.setattr(llm, "ask_role_json", invoke)
    question = fact_dialogue._ask(
        dict(result="An opening in Dublin"),
        [dict(field="check", issue="Which screening?")],
        [],
        [dict(value="Lima")],
        dict(assessment="reported", relation="conflicts"),
    )
    assert question == dict(check="Which entry distinguishes the two screenings?") and len(queries) == 2


@pytest.mark.parametrize(
    "variation",
    ["matching", "no_interview", "older_quote", "restatement", "wrong_scope", "old_pin", "withdrawn", "uncertain", "new_origin", "missing_peer", "no_quote"],
)
def test_a_refutation_needs_a_prior_question_a_fresh_reply_and_a_current_confirmed_peer(variation):
    ctx = dict(memory=[dict(pin="same", status="confirmed")], verified_origins=0)
    row = dict(conclusion=dict(outcome="refuted", peer=0), assessment="contradicted", relation="conflicts")
    findings = dict(anchor_span=[18, 42], h2="contradiction", h3="matched")
    prior = [dict(compared=["same"], journal_size=17, needs_evidence=True, relation="conflicts")]
    if variation == "no_interview":
        prior.clear()
    if variation == "older_quote":
        findings["anchor_span"] = [0, 5]
    if variation == "restatement":
        row["assessment"] = "restated"
    if variation == "wrong_scope":
        findings["h3"] = "mismatch"
    if variation == "old_pin":
        ctx["memory"][0]["pin"] = "other"
    if variation == "withdrawn":
        ctx["memory"][0]["status"] = "attributed"
    if variation == "uncertain":
        row["conclusion"]["outcome"] = "unresolved"
    if variation == "new_origin":
        ctx["verified_origins"] = 1
    if variation == "missing_peer":
        row["conclusion"]["peer"] = -1
    if variation == "no_quote":
        findings["anchor_span"] = []
    assert fact_intake._refuted(row, ctx, prior, findings) is (variation == "matching")
