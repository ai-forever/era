"""Publication, recovery and delivery boundary regressions for a standalone owner."""

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import pytest

from era.foundation import config
from era.foundation.autonomy_journal import digest
from era.hosts.autonomy_backend import PublicationInterrupted
from era.hosts.chat_lifecycle import reconcile_turn
from era.hosts.publication_hold import _check_unadmitted
from era.hosts.standalone_session import StandaloneSession


@pytest.mark.parametrize("stage", ["begin", "slice", "facts"])
def test_failed_turn_preserves_uncertain_stage_until_owner_resolution(stage: str) -> None:
    owner = Mock()
    service = owner.service
    service.namespace = "scope"
    service.session_task.return_value = {"state": "recovery_required"}
    oid = "autonomy-" + stage + ":" + digest(["scope", "sid", "key"])

    def rows(statement, args=()):
        if "blocking_stages" in statement:
            return [] if owner.interrupt_task.called else [(oid,)]
        query = Mock()
        query.fetchone.return_value = ("recovery_required",)
        return query

    service.db.execute.side_effect = rows
    for reason in ("worker_turn_failed", "host_closed", None):
        state = reconcile_turn(owner, "sid", "key", reason=reason)
        assert state["unresolved_turn"] and state["unresolved_operations"] == [oid]
        assert state["automatic_replay"] is False
        owner.interrupt_task.assert_not_called()
    confirmed = reconcile_turn(owner, "sid", "key", reason="owner_confirmed_worker_stopped")
    assert not confirmed["unresolved_turn"] and confirmed["interrupted_stages"] == [oid]
    owner.interrupt_task.assert_called_once_with("key", reason="owner_confirmed_worker_stopped")


@pytest.mark.parametrize("reason", ["network", "rate_limit", "model_json", "response_schema", "call_limit"])
def test_publication_interruption_has_explicit_action_and_no_private_diagnostics(reason: str) -> None:
    failure = PublicationInterrupted({"error": {"error_type": reason, "retryable": True, "message": "private response"}}, "operation")
    assert failure.core_retryable and not failure.automatic_retry
    assert failure.reason == reason and reason in str(failure)
    assert failure.action == "settle_publications_with_owner_key" and failure.action in str(failure)
    assert "private" not in str(failure)
    assert PublicationInterrupted({"error": {"error_type": "private"}}, "operation").reason == "operation_interrupted"


@pytest.mark.parametrize("marker", ["", "response_schema", "untrusted error"])
def test_optional_fact_failure_is_distinct_from_an_ordinary_empty_result(marker: str) -> None:
    owner = Mock()
    owner.service.namespace = "scope"
    owner._sid.return_value = "sid"
    owner.service.db.execute.return_value.fetchone.return_value = (json.dumps({"facts": [], "rejected": marker}),)
    original = {"artifacts": []}
    with patch("era.hosts.standalone_session.lease_active", return_value=True):
        result = StandaloneSession._deliver(owner, "key", original)
    if not marker:
        assert result == original
    else:
        status = result["task_fact_verification"]
        assert status["status"] == "rejected" and status["automatic_retry"] is False
        assert status["reason"] in ("response_schema", "task_fact_rejected")
        assert "untrusted" not in json.dumps(result)
    assert original == {"artifacts": []}


def _draft():
    member = {"id": "a", "version": 1, "retired": 0, "author_id": "worker", "epoch": "12", "status": config.ST_NEW}
    slot = {"artifact_id": "a", "spec": {}, "candidate_epoch": "12", "judgments": [{}, {}, {}]}
    core = Mock()
    core.execute.return_value.fetchall.return_value = [member]
    core.execute.return_value.fetchone.return_value = None
    repo = Mock()
    repo.has_judgments.return_value = repo.has_verdict.return_value = False
    return member, slot, core, repo


def test_candidate_draft_preserves_vote_proposals_without_applying_them() -> None:
    _, slot, core, repo = _draft()
    with patch("era.hosts.publication_hold.db.judge_records", return_value=repo):
        assert _check_unadmitted(core, [slot, {}], "task", "worker") == ["a"]
        repo.recorded_votes.assert_not_called()


@pytest.mark.parametrize("change", ["version", "owner", "status", "retired", "epoch", "unexpected", "edge", "vote", "verdict", "duplicate", "missing"])
def test_candidate_proof_fails_closed_on_any_unaccounted_effect(change: str) -> None:
    member, slot, core, repo = _draft()
    slots = [slot, {}]
    if change in {"version", "retired", "status", "epoch"}:
        member[change] = {"status": config.ST_VERIFIED, "version": 2, "retired": 1, "epoch": "13"}[change]
    elif change == "owner":
        member["author_id"] = "other"
    elif change == "unexpected":
        core.execute.return_value.fetchall.return_value.append({**member, "id": "b"})
    elif change == "edge":
        core.execute.return_value.fetchone.return_value = (1,)
    elif change == "vote":
        repo.has_judgments.return_value = True
    elif change == "verdict":
        repo.has_verdict.return_value = True
    elif change == "duplicate":
        slots.append(slot)
    elif change == "missing":
        slots = [{}]
    with patch("era.hosts.publication_hold.db.judge_records", return_value=repo), pytest.raises(ValueError, match="evidence_incomplete"):
        _check_unadmitted(core, slots, "task", "worker")


def test_expired_delivery_returns_a_history_marker_without_active_artifacts() -> None:
    from era.hosts.standalone_session import ExpiredDelivery

    owner = Mock()
    owner.service.session_task.return_value = {"borrow_id": "old"}
    with patch("era.hosts.standalone_session.lease_active", return_value=False), pytest.raises(ExpiredDelivery) as refused:
        StandaloneSession._deliver(owner, "key", {"artifacts": [{"id": "previous"}]})
    assert str(refused.value) == "borrow_no_longer_valid"
    assert refused.value.receipt["historical"] is True
    assert refused.value.receipt["artifacts"] == []
    assert refused.value.receipt["availability"]["automatic_retry"] is False


def test_settle_after_an_earlier_member_deactivated_the_session() -> None:
    from era.hosts.publication_hold import hold_local_quota
    from contextlib import nullcontext

    service = Mock()
    service.lock = nullcontext()
    service.journal.transaction.return_value = nullcontext()
    service.namespace = "scope"
    service.session_task.return_value = {"state": "experience_staged", "report": {"outcome": "success"}}
    service.db.execute.return_value.fetchone.return_value = None
    assert hold_local_quota(service, "session", "key") is None
    service.session_task.assert_called_once_with("session", "key", active=False)


@pytest.mark.parametrize("charge", [0.01, -0.05])
def test_old_panel_with_publication_credit_does_not_authorize_hold(charge: float) -> None:
    _, slot, core, repo = _draft()
    slot["panel"] = {"artifact_id": "a", "publication_epoch": "12", "verdicts": slot["judgments"]}
    repo.verdict_pair.return_value = [{"detail": json.dumps({"publication_delta": charge})}]
    repo.recorded_votes.return_value = [{}, {}, {}]
    with patch("era.hosts.publication_hold.db.judge_records", return_value=repo), pytest.raises(ValueError, match="evidence_incomplete"):
        _check_unadmitted(core, [slot, {}], "task", "worker")


def test_exact_deadline_requires_original_evidence() -> None:
    from era.storage.owner_upgrade import _deadlines, _exact_deadlines

    conn = Mock()
    request = {"text": "original"}
    deadline = 1800000000.375
    data = {"request": request, "deadline": deadline, "request_hash": digest(request)}
    legacy = {}
    openings = [("s", "t", json.dumps(data))]

    def execute(query, *params):
        if "information_schema" in query:
            row = Mock()
            row.fetchone.return_value = ("double precision",)
            return row
        if "FROM events" in query:
            return openings
        if "FROM journal_meta" in query:
            return legacy.items()
        if "SELECT ?::" in query:
            row = Mock()
            row.required_row.return_value = (1800000000.0,)
            return row
        assert "FROM standalone_task_limits" in query
        return [("s", "t", deadline, digest(request))]

    conn.execute.side_effect = execute
    assert _exact_deadlines(conn, []) == [("s", "t", deadline, deadline)]
    with pytest.raises(ValueError, match="original_deadline_and_request_hash_required"):
        _deadlines(conn, [])
    openings.clear()
    with pytest.raises(ValueError, match="exact_deadline_evidence_missing"):
        _exact_deadlines(conn, [])
    legacy["legacy_deadline:" + digest(["s", "t"])] = json.dumps({"stored": 1800000000.0, "original": deadline})
    assert _exact_deadlines(conn, []) == [("s", "t", deadline, deadline)]
    legacy.clear()
    openings.append(("s", "t", json.dumps({**data, "request": {"text": "other"}})))
    with pytest.raises(ValueError, match="task_opening_evidence_mismatch"):
        _exact_deadlines(conn, [])


def test_only_prior_completed_step_can_be_archived() -> None:
    from era.hosts.owner_upgrade import _completed_step

    proof = {"from": "a" * 64, "to": "b" * 64, "namespace": "scope", "requests_sha256": digest([])}
    assert _completed_step(proof, "scope", "b" * 64)
    assert not _completed_step(proof, "scope", "a" * 64)
    assert not _completed_step(proof, "other", "b" * 64)
    assert not _completed_step({**proof, "requests_sha256": None}, "scope", "b" * 64)
    assert not _completed_step({**proof, "from": "b" * 64}, "scope", "b" * 64)
