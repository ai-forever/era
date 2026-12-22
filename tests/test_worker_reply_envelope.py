"""Regression tests for the worker reply envelope and the two independent scopes of success."""

from copy import deepcopy

import pytest

from era.core import worker_report
from era.hosts.experience_dialogue import _envelope
from era.experience import experience_intake


def test_echo_turn_preserves_original_and_does_not_change_payload():
    data = {"context_id": "c", "items": [{"result": "a", "action": "Step 3: ledger.list"}]}
    echoed = {**data, "clarification_id": "turn"}
    prior = deepcopy(echoed)
    assert _envelope(echoed, "turn") == _envelope(data, "turn") == data
    assert echoed == prior


@pytest.mark.parametrize("a,b", [("turn", None), ("turn", "other"), ("", ""), (None, None), (1, 1), (["turn"], ["turn"])])
def test_never_infer_transport_binding_from_worker_content(a, b):
    with pytest.raises(ValueError, match="experience_clarification_mismatch"):
        _envelope({"context_id": "c", "items": [], "clarification_id": a}, b)


def test_partial_outcome_never_licenses_a_failed_change():
    report = worker_report.request("c")
    assert "Step N" in report["instructions"] and "app.method" in report["instructions"]
    assert "never unobserved values" in experience_intake._REVIEW
    text = "Step 3: ledger.list returned two entries. I compared their months."
    item = dict(
        type="check",
        status="observed_success",
        goal="Inspect monthly entries",
        when="Records exist",
        action="Step 3: ledger.list",
        result="Two entries returned",
        check="Inspected the months of both entries",
        limits="No indication that an entry changed",
        evidence=text,
    )
    assert worker_report.field_issues(item, text) == {}
    assert worker_report.field_issues(dict(item, status="failed"), text) == {"status": "negative"}
    assert worker_report.field_issues(dict(item, evidence="Entry updated"), text) == {"evidence": "unsupported"}
