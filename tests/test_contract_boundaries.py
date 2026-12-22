"""Regression checks for public data shapes and database invariants."""

from unittest.mock import Mock

import pytest

from era.experience.provenance import _validate_obligations
from era.hosts import network
from era.hosts.experience_dialogue import _result
from era.hosts.query_backends import QuerySelectionBlocked
from era.hosts.query_tasks import QueryTasks
from era.storage.mindset_records import MindsetRecords


@pytest.mark.parametrize("sources", [["a", "b"], {"a", "b"}])
def test_obligation_accepts_declared_source_collections(sources):
    obligation = {"id": "one", "text": "retain evidence", "sources": ["a"]}
    _validate_obligations([obligation], sources)
    with pytest.raises(ValueError, match="exact source mapping"):
        _validate_obligations([{**obligation, "sources": ["a", "missing"]}], sources)


def test_clarification_has_no_completed_report_fields():
    review = {
        "state": "clarification_required",
        "questions": [{"item": 1}],
        "round": 1,
        "review_sha256": "r",
        "context_id": "context",
        "unresolved": ["item"],
    }
    candidates, pending = _result(review, {})
    assert candidates is None
    assert pending["clarification_id"] == "r"
    assert pending["unresolved"] == ["item"]
    assert pending["publication_dispatched"] is False
    assert not {"task_result", "publication", "publication_receipt"}.intersection(pending)


@pytest.mark.parametrize("status", [200, 400])
def test_non_object_network_reply_is_rejected_and_connection_closed(monkeypatch, status):
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = status
    response.read.return_value = b"[]"
    monkeypatch.setattr(network, "_tls", Mock())
    monkeypatch.setattr(network.http.client, "HTTPSConnection", Mock(return_value=connection))
    with pytest.raises(ValueError, match="invalid_network_response"):
        network.request("https://example.invalid", "ca", "cert", "key", {})
    connection.close.assert_called_once()


def test_missing_aggregate_row_is_distinct_from_null_maximum():
    connection = Mock()
    store = MindsetRecords(connection)
    connection.execute.return_value.fetchone.side_effect = [(None,), None]
    assert store.last_version("example")[0] is None
    with pytest.raises(RuntimeError, match="aggregate_row_missing"):
        store.last_version("example")


def test_non_boolean_capability_does_not_enter_query_context():
    task = {"evidence": {"capability:read": {"name": "read", "kind": "capability", "value": "false"}}}
    with pytest.raises(ValueError, match="invalid_capability_evidence"):
        QueryTasks._context(task)


def test_invalid_external_receipt_state_is_rejected():
    with pytest.raises(ValueError, match="invalid_selection_receipt_state"):
        QuerySelectionBlocked({"state": None})
