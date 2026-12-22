"""A pending signed observation belongs to the original Desktop task."""

from __future__ import annotations

import json
from pathlib import Path
import time
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from era.foundation.runtime_io import digest
from era.hosts import desktop_session as desktop


@pytest.fixture
def owner(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    sid = str(uuid4())
    monkeypatch.setenv("CODEX_THREAD_ID", sid)
    session = MagicMock()
    session.config = {"namespace": "office"}
    session.binding = {"session_id": sid, "client": "codex-desktop-skill", "project_id": "project-" + digest(str(Path.cwd().resolve()))[:24]}
    session.status.return_value = {"status": "ON", "tasks": [{"task_key": "existing", "state": "recovery_required"}], "unresolved_operations": []}
    session.service.db.execute.return_value.fetchone.return_value = (time.time() + 120,)
    session.service.session_task.return_value = {
        "pending_observation": {"event_id": "private-event", "version": "private-version", "sha256": "private-digest"},
        "slice": {"artifacts": [{"body": "private-body"}]},
    }
    session.follow_up.return_value = {"artifacts": []}
    session.model_call_summary.return_value = {}
    session.service.record_delivery.return_value = {"level": "prepared"}
    with patch.object(desktop, "StandaloneSession") as create:
        create.return_value.__enter__.return_value = session
        yield session


def _call(capsys, cmd: str, *args: str, rc: int = 0) -> dict:
    assert desktop.main(["--config", "owner.json", cmd, *args]) == rc
    captured = capsys.readouterr()
    assert not (captured.err if rc == 0 else captured.out)
    value = captured.out if rc == 0 else captured.err
    assert "private-" not in value
    return json.loads(value)


@pytest.mark.parametrize("state", ["running", "recovery_required"])
def test_pending_observation_requires_same_signed_file(owner, capsys, state):
    owner.status.return_value["tasks"][0]["state"] = state
    status = _call(capsys, "status")
    assert status["busy"] and status["reason"] == "observation_refresh_incomplete"
    assert status["command"] == "follow-up" and status["automatic_retry"] is False
    assert status["reuse_arguments"] == ["--task-key", "--query", "--observation-file"]
    assert "repeat_signed_follow_up" in status["next_action"] and "original_chat" in status["next_action"]
    for key in ("existing", "other"):
        blocked = _call(capsys, "ask", "--task-key", key, "--text", "private-text", rc=1)
        assert blocked["error"] == blocked["reason"] == status["reason"]
        assert blocked["next_action"] == status["next_action"]
    by_id = _call(capsys, "follow-up", "--task-key", "existing", "--query", "private-query", "--observation-event-id", "private-event", rc=1)
    assert by_id["next_action"] == status["next_action"]
    owner.start.assert_not_called()
    owner.open_task.assert_not_called()
    owner.query.assert_not_called()
    owner.follow_up.assert_not_called()
    owner.service.record_delivery.assert_not_called()
    owner.interrupt_task.assert_not_called()


@pytest.mark.parametrize("kind", ["observation_source", "tool_result"])
def test_signed_replay_goes_through_owner_once(owner, capsys, kind):
    document = {
        "body": {"namespace": "office", "session_id": owner.binding["session_id"], "task_key": "existing", "event_id": "delta", "observation": {"event": kind}},
        "signature": "private-signature",
    }
    Path("signed.json").write_text(json.dumps(document), "utf8")
    result = _call(capsys, "follow-up", "--task-key", "existing", "--query", "private-query", "--observation-file", "signed.json")
    owner.follow_up.assert_called_once_with("existing", observation_event_id="delta", query="private-query", signed=document)
    assert result["status"] == "slice_updated" and result["slice"]["artifacts"] == []


def test_recovery_hint_is_private(owner, capsys, monkeypatch):
    monkeypatch.setenv("CODEX_THREAD_ID", str(uuid4()))
    status = _call(capsys, "status")
    assert not status["tasks"] and status["next_action"] == "check_status_in_original_chat"
    blocked = _call(capsys, "ask", "--task-key", "another", "--text", "private-text", rc=1)
    assert blocked["next_action"] == status["next_action"]
    owner.service.session_task.assert_not_called()
    owner.start.assert_not_called()


def test_deadline_and_other_recovery_do_not_offer_signed_retry(owner, capsys):
    owner.status.return_value["unresolved_operations"] = [{"id": "private-id"}]
    assert _call(capsys, "status")["reason"] == "recovery_required"
    owner.status.return_value["unresolved_operations"] = []
    owner.service.db.execute.return_value.fetchone.return_value = (time.time() - 1,)
    assert _call(capsys, "status")["reason"] == "task_deadline_elapsed"
    owner.service.session_task.assert_not_called()
    owner.service.db.execute.return_value.fetchone.return_value = (time.time() + 120,)
    owner.service.session_task.return_value = {}
    assert _call(capsys, "ask", "--task-key", "existing", "--text", "private-text", rc=1)["error"] == "standalone_recovery_required"
    owner.status.return_value["tasks"][0]["state"] = "finished"
    owner.service.db.execute.return_value.fetchone.return_value = ("finished",)
    assert _call(capsys, "ask", "--task-key", "existing", "--text", "private-text", rc=1)["error"] == "use_new_task_key_for_finished_task"
