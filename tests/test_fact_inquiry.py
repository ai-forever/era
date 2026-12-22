"""Independent, non-adjudicating fact inquiries."""

from copy import deepcopy
import json

import pytest

from era.experience import fact_inquiry as review
from era.models.codex_schema import check_local

_ITEM = dict(type="fact", result="Orion moved in May", when="May", evidence="Orion moved in May.")
_PEERS = [dict(index=0, subject="Orion", period="April", statement="Orion moved in April", status="attributed")]


def test_novel_item_never_spends_a_judgment(monkeypatch):
    monkeypatch.setattr(review.llm, "ask_role_json", lambda *a, **kw: pytest.fail("unexpected judge"))
    assert review.inspect_related(_ITEM, [], []) == []


def test_independent_inputs_strict_schema_fields_and_duplicate_issues(monkeypatch):
    calls = []

    def respond(role, tier, system, user, **options):
        assert (role, tier) == ("judge", "fast") and options["repair_json"] is False
        fmt = options["response_format"]["json_schema"]
        assert fmt["name"] == "era_fact_inquiry_v1" and fmt["strict"]
        assert json.loads(user) == dict(item=_ITEM, peers=_PEERS, history=[dict(field="when", issue="Which month?")])
        calls.append(system.splitlines()[1])
        out = {"issues": [dict(field="evidence", issue="Which record dates the move?")]}
        if len(calls) == 3:
            out = {"issues": [dict(field="check", issue="How was the original date checked?")]}
        check_local(out, fmt["schema"])
        return out

    monkeypatch.setattr(review.llm, "ask_role_json", respond)
    inputs = (dict(_ITEM, verdict="private"), [dict(_PEERS[0], votes=["private"])], [dict(role="strict", field="when", issue="Which month?", votes=True)])
    old = deepcopy(inputs)
    assert review.inspect_related(*inputs) == [
        dict(role="strict", field="evidence", issue="Which record dates the move?"),
        dict(role="context", field="check", issue="How was the original date checked?"),
    ]
    assert inputs == old
    assert calls == ["[JUDGE] strict", "[JUDGE] practical", "[JUDGE] context"]


def test_no_gap_returns_no_votes(monkeypatch):
    calls = []

    def respond(role, *a, **kw):
        calls.append(role)
        assert "private-value" not in a[2]
        return dict(issues=[])

    monkeypatch.setattr(review.llm, "ask_role_json", respond)
    assert review.inspect_related(dict(_ITEM, limits="password=private-value"), _PEERS, []) == []
    assert calls == ["judge"] * 3


@pytest.mark.parametrize(
    "response",
    [
        None,
        {},
        dict(issues=None),
        dict(issues=[], verdict="accept"),
        dict(issues=[None]),
        dict(issues=[dict(field="result", issue="")]),
        dict(issues=[dict(field="other", issue="thing")]),
        dict(issues=[dict(field="check", issue="password=value")]),
        dict(issues=[dict(field="result", issue="x" * 501)]),
        dict(issues=[dict(field="when", issue="x", role="context")]),
        dict(issues=[dict(field="when", issue="x")] * 2),
    ],
)
def test_bad_issue_cannot_silently_clear_a_gap(monkeypatch, response):
    monkeypatch.setattr(review.llm, "ask_role_json", lambda *a, **kw: response)
    with pytest.raises(ValueError, match="invalid_fact_inquiry"):
        review.inspect_related(_ITEM, _PEERS, [])
