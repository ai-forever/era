"""Binary selection must survive contradictory, incomplete and mixed evidence without content leakage."""

from copy import deepcopy
import itertools
import json

import pytest

from era.core import worker_report
from era.experience import strict_decision as final, fact_intake
from era.foundation.runtime_io import digest
from era.hosts.experience_dialogue import _result
from tests.test_citation_contracts import _item


def _case(n=2):
    items = [dict(_item(), result=f"Delta moved to city {i}.", evidence=f"Delta moved to city {i}.") for i in range(n)]
    raw = dict(items=items, context_id="c")
    journal = "\n".join(x["evidence"] for x in items)
    data = dict(
        positive_experience=raw,
        required_issues=[{} for _ in items],
        journal=journal,
        final_review="No additional reply.",
        fact_context=fact_intake.context(items, journal, {}),
    )
    receipt = dict(context_id="c", experience_sha256=digest(raw))
    return raw, data, receipt


def _answer(raw, yes):
    return dict(
        decisions=[
            dict(
                item=i,
                decision="accept" if flag else "reject",
                quote=r["evidence"] if flag else "",
                relation="none",
                compared=[],
                reason="attributed" if flag else "unsupported",
                basis="The record is sufficient." if flag else "The records conflict.",
            )
            for i, (r, flag) in enumerate(zip(raw["items"], yes, strict=True))
        ]
    )


@pytest.mark.parametrize("yes", list(itertools.product([False, True], repeat=3)))
def test_binary_batch_preserves_binding_and_indices(monkeypatch, yes):
    raw, data, receipt = _case(3)
    saved = deepcopy(data)

    def answer(role, tier, system, user, **kwargs):
        assert role == "fa" and "final_review" in json.loads(user)
        fmt = kwargs["response_format"]["json_schema"]
        assert fmt["name"] == "era_strict_decision_v1"
        assert fmt["schema"]["properties"]["decisions"]["items"]["properties"]["decision"]["enum"] == ["accept", "reject"]
        return _answer(raw, yes)

    monkeypatch.setattr(final.llm, "ask_role_json", answer)
    review = final.choose(data, receipt)
    assert data == saved and not review["questions"] and not review.get("unresolved")
    assert [r["decision"] == "accept" for r in review["final_decisions"]] == list(yes)
    assert all(r["confidence"] not in ("pending", "disputed", "unknown") for r in review["fact_checks"])
    selected = [r for r, y in zip(raw["items"], yes, strict=True) if y]
    expected = worker_report.proposals(dict(raw, items=selected), "c", data["journal"])
    assert _result(review, data) == (expected, None)
    with pytest.raises(ValueError, match="selection_mismatch"):
        final.selected(dict(raw, items=raw["items"][::-1]), review)


@pytest.mark.parametrize("invalid", ["unknown", "skip", "insufficient", "none", "pending", "", None, False, 0])
def test_no_third_option_or_fake_rejection(monkeypatch, invalid):
    raw, data, receipt = _case()
    calls = []

    def answer(*args, **kw):
        calls.append(1)
        result = _answer(raw, [False, True])
        result["decisions"][0]["decision"] = invalid
        return result

    monkeypatch.setattr(final.llm, "ask_role_json", answer)
    with pytest.raises(ValueError, match="invalid_strict_decision"):
        final.choose(data, receipt)
    assert len(calls) == 2 and "final_decisions" not in receipt


@pytest.mark.parametrize("change", ["quote", "fields", "position", "polarity", "numeric", "peer", "duplicate"])
def test_accept_is_not_a_technical_override(change):
    raw, data, _ = _case()
    answer = _answer(raw, [True, False])
    row = answer["decisions"][0]
    if change == "quote":
        row["quote"] = "fabricated"
    if change == "fields":
        data["required_issues"][0]["limits"] = "missing"
    if change == "position":
        row["item"] = True
    if change == "polarity":
        raw["items"][0]["result"] = "Delta did not move to city 0."
    if change == "numeric":
        raw["items"][0]["result"] = "Delta moved to city 9."
    if change == "peer":
        row["compared"] = [0]
    if change == "duplicate":
        answer["decisions"][1]["item"] = 0
    with pytest.raises(final.verdicts.Invalid):
        final._validate(answer, data)


@pytest.mark.parametrize(
    "reply,expected",
    [
        ({"advisories": [{"id": "a"}]}, "yes"),
        ({"artifacts": [{"id": "a"}]}, "yes"),
        ({"artifacts": [], "advisories": []}, "no"),
        ({"clarification": {"id": "c"}}, None),
        ({"encoding_recovery": {"id": "e"}}, None),
        ({"availability": {"status": "unavailable"}}, None),
    ],
)
def test_terminal_delivery_only(reply, expected):
    from era.core.decision_policy import decision_mode
    from era.hosts.network_owner import NetworkOwner

    with decision_mode("strict"):
        assert NetworkOwner._delivery_verdict(reply).get("delivery_decision") == expected
    with decision_mode("soft"):
        assert "delivery_decision" not in NetworkOwner._delivery_verdict(reply)


def test_review_schema_is_stable_when_adding_evidence_guidance(monkeypatch):
    from era.experience import experience_intake as intake

    def answer(*args, **kwargs):
        fmt = kwargs["response_format"]["json_schema"]
        assert fmt["name"] == "era_experience_intake_v1"
        assert set(fmt["schema"]["properties"]) == {"items", "fact_checks"}
        return {"items": [], "fact_checks": []}

    monkeypatch.setattr(intake.llm, "ask_role_json", answer)
    intake._ask(intake._REVIEW + "\nAdditional instructions.", {"fact_context": [{"item": 0}]}, lambda _: None)


def test_unknown_operand_is_no_permission_in_strict():
    from era.core import instance_rules
    from era.core.decision_policy import decision_mode

    rule = dict(schema=instance_rules.VERSION, kind="site", units={}, condition={})
    graph = dict(state="incomplete", objects=[])
    with decision_mode("strict"):
        assert instance_rules.compare(graph, rule) == dict(mode="compare", decision="FALSE", reason="incomplete")
    with decision_mode("soft"):
        assert instance_rules.compare(graph, rule)["decision"] == "UNKNOWN"
