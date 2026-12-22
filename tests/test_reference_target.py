"""An app is a narrower fact than the goal, the action semantics or a credential."""

from __future__ import annotations

import pytest

from era.core.instruction_review import agree
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError, valid_catalog_evidence
from era.core.source_review import confirm_target_app, target_format
from era.foundation.runtime_io import digest

_TEXT = "Open Billing. Review the invoices."


def _source(text):
    f = TaskFragments(text, "fixture")
    ids = [row["fragment_id"] for row in f.items]
    vote = dict(decision="target_app", name="Billing", fragment_id=ids[0], action_fragment_id=ids[-1])
    return f, vote


@pytest.mark.parametrize(
    "text,change",
    [
        (_TEXT, {"name": "billing"}),
        (_TEXT, {"name": "Bill"}),
        (_TEXT, {"decision": "abstain"}),
        (_TEXT, {"fragment_id": "missing"}),
        (_TEXT, {"action_fragment_id": "missing"}),
        (_TEXT, {"debug": "extra"}),
        (_TEXT, {"name": None}),
        ("Enter Billing again. Read billing invoices.", {}),
        ("Enter BillingNow. View invoices.", {}),
        ("Open Billing. Open Reports. Check the totals.", {}),
        ("Open it. In Billing, view invoices.", {}),
        ("Open Биллинг.", {"name": "Биллинг"}),
    ],
)
def test_no_free_text_or_unanchored_name(text, change):
    f, vote = _source(text)
    assert confirm_target_app(f, vote["action_fragment_id"], lambda role, req: dict(vote, **change)) is None


@pytest.mark.parametrize("text", [_TEXT, "Review my Billing invoices."])
def test_scoped_name_does_not_resolve_any_action(text):
    f, vote = _source(text)
    calls = []

    def blind(role, req):
        assert req == {"fragments": f.items, "action_fragment_id": vote["action_fragment_id"]}
        calls.append(role)
        return vote.copy()

    row = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=vote["action_fragment_id"],
        goal="review",
        relation="service",
        constraints=[],
        coverage=[],
        constraint_evidence=[],
        unresolved_discriminators=[],
        subquestions=[],
        requested_sources=[],
    )
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree") as err:
        agree(f, {}, row, dict(row, goal="look up"), confirm_target=blind)
    proof = err.value.catalog_evidence
    assert err.value.disagreement_fields == ("goal",)
    assert proof == dict(readers=[False, False], app="billing", task_sha256=f.task_sha256, target_review_sha256=digest([vote, vote]))
    assert calls == ["fa", "verifier"]
    assert confirm_target_app(f, vote["action_fragment_id"], lambda role, req: vote if role == "fa" else dict(vote, decision="abstain")) is None
    status = dict(error_code=str(err.value), disagreement_fields=["goal"], catalog_evidence=proof)
    assert valid_catalog_evidence(status)
    assert not valid_catalog_evidence(dict(status, disagreement_fields=["sources"]))
    assert not valid_catalog_evidence(dict(status, disagreement_fields=["action"]))
    for change in (dict(readers=[True, True]), dict(readers=[True, False]), dict(target_review_sha256="bad"), dict(extra=True)):
        assert not valid_catalog_evidence(dict(status, catalog_evidence=dict(proof, **change)))
    assert not valid_catalog_evidence(dict(status, catalog_evidence={k: v for k, v in proof.items() if k != "target_review_sha256"}))
    assert target_format()["json_schema"]["name"] == "era_reference_target_v1"
    assert set(target_format()["json_schema"]["schema"]["required"]) == set(vote)
    for base in ({"constraints": ["read only"]}, {"facts": {"source.app.id": "old"}}, {"batch_restriction": True}):
        with pytest.raises(SituationEncodingError) as refusal:
            agree(f, base, row, dict(row, goal="look up"), confirm_target=blind)
        assert not refusal.value.catalog_evidence
    assert calls == ["fa", "verifier"]
