"""Regressions for owner lifecycle, immutable receipts and query-only material validity."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest

from era.hosts.chat_lifecycle import ChatLifecycle, reconcile_turn
from era.hosts.network_owner import NetworkOwner, RequestError, _publication_receipt
from era.hosts.query_catalog import QueryCatalogBackend
from era.hosts.query_fa import QueryFABackend, QueryFAError
from era.hosts.report_receipts import report_receipt
from era.hosts.task_scoped_fa import TaskScopedFA
from era.hosts.terminal_cli import initialize, publication_command
from era.hosts.terminal_profile import load_config
from era.experience.memory_publication import current_memory
from era.foundation.autonomy_journal import digest


def test_new_project_requires_clean_terminal_exit(tmp_path):
    cfg = tmp_path / "cfg"
    cfg.write_text("settings")
    first = ChatLifecycle(tmp_path, "one", cfg)
    first.record("turn_running", unresolved_turn=True)
    first.release()
    with pytest.raises(ValueError, match="project_mismatch"):
        ChatLifecycle(tmp_path, "two", cfg, resume=True)
    with pytest.raises(RuntimeError, match="resolved_turn"):
        ChatLifecycle(tmp_path, "one", cfg, resume=True)
    first.record("closed", unresolved_turn=False)
    next_chat = ChatLifecycle(tmp_path, "two", cfg, resume=True)
    assert next_chat.value["previous_run_id"] == first.value["run_id"]
    assert next_chat.value["previous_project"] == "one"
    next_chat.release()
    cfg.write_text("changed")
    with pytest.raises(ValueError, match="recorded_config"):
        ChatLifecycle(tmp_path, "two", cfg, resume=True)


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [("completed", "no_pending_local_reports", "not_claimed"), ("pending", "evidence_too_large", "pending"), ("completed", "judged", "completed")],
)
def test_application_result_is_distinct_from_publication(status, reason, expected):
    receipt = report_receipt(
        {"event_id": "id", "seq": 1, "sha256": "a" * 64}, {"verification": {"status": status, "reason": reason}}, requested=True, outcome="success"
    )
    assert receipt["decision"] == "no_new_version"
    assert receipt["application_verification"] == {"status": expected, "reason": reason}


def test_read_back_missing_ack_without_any_submission():
    owner = Mock()
    service = owner.service
    service.session_task.return_value = {"state": "published", "report": {"outcome": "success"}, "publication": {"learning_applied": True}}

    def query(command, args=()):
        if "blocking_stages" in command:
            return []
        rows = Mock()
        rows.fetchone.return_value = ("evt", 1, "a" * 64) if "task_result" in command else ("published",)
        return rows

    service.db.execute.side_effect = query
    result = reconcile_turn(owner, "thread", "key", reason="worker_stopped")
    assert result["publication_receipt"]["report_receipt"]["event_id"] == "evt"
    assert not result["unresolved_turn"]
    owner.submit_report.assert_not_called()
    owner.interrupt_task.assert_not_called()


def test_explicit_withdrawal_compares_previous_hash(tmp_path):
    root = tmp_path / "scope"
    with patch("era.storage.pg.settings_from_env"), patch("era.storage.pg.checkout"), patch("era.storage.pg.release"):
        path = initialize(root, "scope", allow_empty=False)["config"]
    config = load_config(path)
    output = root / "live.json"
    with pytest.raises(ValueError, match="previous_hash_conflict"):
        publication_command(path, operation_id="mismatch", output=output, expected_previous_sha256="b" * 64, withdrawal_reason="expired")
    assert not output.exists()
    result = publication_command(path, operation_id="remove", output=output, expected_previous_sha256=config["memory_sha256"], withdrawal_reason="expired")
    ready = current_memory(load_config(output))
    assert ready["sha256"] == result["memory"]["sha256"] != config["memory_sha256"]
    assert ready["revision"].startswith("withdrawn-")
    assert json.loads(Path(ready["path"]).read_text())["cards"] == []
    with pytest.raises(ValueError, match="invalid_withdrawal"):
        publication_command(output, operation_id="blank", expected_previous_sha256=ready["sha256"], withdrawal_reason="  ")


def test_dependency_expiry_bounds_local_delivery(tmp_path):
    backend = QueryCatalogBackend(tmp_path / "items", "scope")
    admitted = {
        "cards": [{"id": "answer", "valid_until": 40}, {"id": "dependency", "valid_until": 20}],
        "source_count": 2,
        "admitted_count": 2,
        "rejections": {},
    }
    with (
        patch.object(backend, "_check", return_value=({"revision": "r1"}, admitted, Mock(catalog_digest="digest"))),
        patch(
            "era.hosts.query_catalog.select_query", return_value={"materials": [{"role": "answer", "id": "answer"}, {"role": "dependency", "id": "dependency"}]}
        ),
    ):
        result = backend.select(question="check", intent=None, facts=None, capabilities=None, address=None, budget=None)
    assert result["catalog_valid_until"] == 20


def test_catalog_change_is_not_charged_as_a_model_request(tmp_path):
    def stopped(*args, **kwargs):
        error = ValueError("query_catalog_changed_requires_new_query")
        error.provider_attempts = error.provider_dispatches = error.known_provider_attempts = 0
        error.accounting_state = "not_dispatched"
        raise error

    backend = QueryFABackend(tmp_path / "items", "scope", stopped, timeout_seconds=20)
    card = {"id": "example", "version": 1}
    with (
        patch.object(backend, "_load", return_value=({"revision": "r"}, {"cards": [card]})),
        patch("era.hosts.query_fa._metadata", return_value=card),
        patch("era.hosts.query_fa.select_query"),
    ):
        with pytest.raises(QueryFAError, match="fa_catalog_changed_during_selection") as failure:
            backend.select(question="test", selection_context={"query_id": "request-1"})
    assert failure.value.retrieval_counts["addressing_model_requests"] == 0
    assert failure.value.retrieval_counts["provider_dispatches"] == 0
    assert failure.value.fa_trace["turns"][0]["not_dispatched"] is True


def test_expiry_does_not_elevate_corruption_to_read_only(tmp_path):
    config = {"memory_path": str(tmp_path / "missing"), "namespace": "test"}
    with patch("era.hosts.task_scoped_fa.current_memory", side_effect=ValueError("memory_not_ready:expired:no_current_admitted_materials")):
        assert TaskScopedFA(config, Mock()).read_only_expired
    with patch("era.hosts.task_scoped_fa.current_memory", side_effect=ValueError("hash_mismatch")):
        with pytest.raises(ValueError, match="hash_mismatch"):
            TaskScopedFA(config, Mock())


def test_candidate_correspondence_and_revocation_on_cache_hit(tmp_path):
    response = _publication_receipt({"skipped_experiences": [{"index": 0, "reason": "duplicate"}]}, ["one\r\n", "one", "two"])
    assert response["candidates"][0]["input_positions"] == [0, 1]
    acl = tmp_path / "grants.json"
    acl.write_text(json.dumps({"clients": {"fingerprint": {"namespace": "group", "client": "client", "agent": "agent", "permissions": ["publish"]}}}))
    owner = MagicMock(binding=None, config={"namespace": "group"}, direct=None, memory_mode="bastion")
    network = NetworkOwner(owner, acl)
    op = digest([["group", "client", "agent"], "event"])
    network._remember(op, response)
    request = {"action": "receipt", "namespace": "group", "operation": "event"}
    assert network.cached_receipt("fingerprint", request) == response
    acl.write_text('{"clients":{}}')
    with pytest.raises(RequestError, match="access_denied"):
        network.cached_receipt("fingerprint", request)


def test_plain_desktop_chat_cannot_claim_evidence():
    from era.hosts.desktop_session import _delivery

    owner = Mock()
    draft = {"application_templates": [{"applied": True}]}
    owner.service._practice_journal.return_value = []
    assert _delivery(owner, "sid", "key", draft)["slice"]["application_templates"] == []
    owner.service._practice_journal.return_value = [{"event": "tool_result", "output": "verified text"}]
    ready = _delivery(owner, "sid", "key", draft)["slice"]
    assert ready["application_templates"] == draft["application_templates"]
    assert ready["application_evidence"]["captured"] == [{"ref": "journal:1", "characters": 13}]


def test_missing_postgres_configuration_does_not_reserve_profile(tmp_path, monkeypatch):
    root = tmp_path / "empty"
    monkeypatch.delenv("ERA_PG_HOST", raising=False)
    with pytest.raises(RuntimeError, match="era_postgres_configuration_missing"):
        initialize(root, "scope")
    assert not root.exists()


@pytest.mark.parametrize(("code", "attempts", "held"), [("token_limit", False, True), ("call_limit", True, False), ("network", False, False)])
def test_local_quota_requires_proven_absence_of_dispatch(code, attempts, held):
    from era.hosts.publication_hold import hold_local_quota

    service = MagicMock(namespace="test")
    report = {"result": "result"}
    service.session_task.return_value = {"state": "experience_staged", "task_id": "task", "agent_id": "agent", "report": report}
    service.db.execute.return_value.fetchone.return_value = {"state": "unknown", "payload_hash": digest(report)}
    with patch("era.hosts.publication_hold.db.atomic") as atomic, patch("era.hosts.publication_hold._proof") as proof:
        core = atomic.return_value.__enter__.return_value
        core.execute.return_value.fetchone.side_effect = [
            {"error": json.dumps({"error_type": code, "detail": "LLMAdmissionError"})},
            (1,) if attempts else None,
            None,
        ]
        proof.return_value = {"attempt_ids": [], "unadmitted_candidates": []}
        assert hold_local_quota(service, "sid", "key") == (code if held else None)
        assert service.record_publication_hold.called == held
        assert service._save_task.called == held
        assert proof.called == held
