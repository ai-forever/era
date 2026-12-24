"""Local Solo and Anarchy use genuine host lifecycle and a deterministic offline FA."""

import json
import os
import time
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from era.core.decision_policy import memory_mode
from era.hosts.desktop_session import DesktopBusy, dispatch
from era.hosts.host_signing import sign_host_event
from era.hosts.network_errors import RequestError
from era.hosts.standalone_session import StandaloneSession, initialize
from era.hosts.terminal_host import StandaloneTerminalHost
from era.models.model_registry import ModelProvider, use_model_provider
from era.models.model_role_transport import active_role

pytestmark = pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="Disposable PostgreSQL required")


@pytest.mark.parametrize("mode", ["solo", "anarchy"])
def test_direct_local_hosts(tmp_path, mode):
    # A standalone installation selects its root once for the lifetime of the process.
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, sys.path)))
    proc = subprocess.run(
        [sys.executable, "-B", __file__, mode, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.returncode == 0, proc.stderr[-2500:]


def _exercise(tmp_path, mode):
    calls = []

    class Local:
        def complete(self, request, *, deadline, is_active):
            assert active_role.get() == "fa" and is_active() and memory_mode() == mode
            schema = request["response_format"]["json_schema"]["name"]
            packet = json.loads(request["messages"][1]["content"])
            assert "private tool output" not in str(packet)
            if schema == "era_fa_write_v1":
                reply = {"decision": "new", "target": ""}
            else:
                assert schema == "era_fa_search_v1"
                reply = {"ids": [card["id"] for card in packet["cards"]]}
            calls.append(schema)
            return dict(
                model=request["model"],
                _era_transport=dict(status="completed", backend="offline", model=request["model"], model_identity_verified=True),
                choices=[dict(message=dict(role="assistant", content=json.dumps(reply)), finish_reason="stop")],
            )

    roles = ("worker", "fa", "verifier", "condense", "judge", "reviser")
    settings = dict(model_backend="offline", role_models={k: {"model": "local-" + k} for k in roles}, context_tokens=262144, max_output_tokens=4096)
    with use_model_provider(ModelProvider("offline", lambda cfg: Local())):
        created = initialize(tmp_path / "owner", "team", settings, memory_mode=mode)
        installation = created["config"], mode, calls
        _local_hosts(installation, tmp_path)
        _shutdown_expiry(installation, tmp_path)


def _local_hosts(installation, tmp_path):
    cfg, mode, calls = installation
    report = dict(outcome="success", result="Completed", journal="Observed output", experience_candidates=["Sort the table by project first."])
    host = StandaloneTerminalHost(cfg, "writer", tmp_path, "test")
    try:
        assert mode in host.instructions
        assert "retry_encoding" not in host.tool["inputSchema"]["properties"]["action"]["enum"]
        host.begin_turn("Sort the table", time.time() + 180, "one")
        opened = host.call("open_task", {})
        assert opened["experience_request"]["context_id"]
        assert host.call("query", {})["state"] == "empty"
        assert not calls
        with pytest.raises(RuntimeError, match="before_switch"):
            host.owner.start("other", "team", tmp_path, client="codex-era-terminal", build="test")
        with pytest.raises(RuntimeError, match="finished_tasks"):
            host.owner.reconfigure(cfg)
        with pytest.raises(ValueError, match="publication_choice"):
            host.owner.submit_report(host.task_key, **report, publish=1)
        result = host.call("report_result", report)
        assert host.call("report_result", report) == result
        assert result["publication_receipt"]["decision"] == "accepted"
        assert result["publication_receipt"]["application_verification"] == {"state": "not_verified", "credited": False}
        assert len(host.owner.model_call_summary(host.task_key)["model_calls"]) == 1
        with pytest.raises(RequestError, match="task_closed"):
            host.owner.open_task(host.task_key, host.turn["text"], deadline=host.turn["deadline"])
        assert host.finish_tasks()["publication_receipt"] == result["publication_receipt"]
        host.begin_turn("Sort another table", time.time() + 180, "two")
        host.call("open_task", {})
        assert host.call("query", {})["advisories"]
        with pytest.raises(ValueError, match="captured_tool_result"):
            host.call("follow_up", {"query": "Any advice?"})
        event = dict(threadId="writer", turnId="two", item=dict(id="tool", type="commandExecution", aggregatedOutput="private tool output"))
        first = host.capture_event(event)
        assert first["receipt_signature"] and host.capture_event(event)["replayed"]
        assert host.call("follow_up", {"query": "New rows?"})["advisories"]
        assert not host.status()["evidence"]
        old_key = host.task_key
        host.finish_tasks()
        assert host.owner.interrupt_task(old_key)["replayed"]
        assert not host.owner.status()["tasks"]
    finally:
        host.close()

    def cmd(action, sid="reader", key="read", **fields):
        args = SimpleNamespace(action=action, task_key=key, text="Sort a table", budget=6000, **fields)
        owner = StandaloneSession(cfg)
        try:
            return dispatch(owner, args, sid, tmp_path)
        finally:
            owner.release_between_desktop_commands()
            owner.dispose()

    first = cmd("ask")
    assert first["slice"]["advisories"] and not first["experience_request"]
    assert first["receipt"]["event_id"] and len(first["model_calls"]) == 1
    assert first["model"] == "local-fa"
    assert cmd("status", "foreign")["tasks"] == []
    with pytest.raises(DesktopBusy):
        cmd("ask", "foreign")
    with pytest.raises(ValueError):
        cmd("interrupt", "foreign")
    with pytest.raises(ValueError, match="captured_tool_result"):
        cmd("follow-up", observation_file=None, observation_event_id="absent", query="Any changes?")
    body = dict(
        namespace="team",
        session_id="reader",
        task_key="read",
        event_id="captured",
        observation=dict(event="tool_result", output="private tool output", captured_at=time.time()),
    )
    path = tmp_path / "capture.json"
    with StandaloneSession(cfg) as owner:
        signed = sign_host_event(owner.host_key_path, body)
        assert not owner.direct._task("read")[3]
        with pytest.raises(PermissionError, match="desktop_report_only"):
            owner.submit_report("read", publish=True, **report)
        owner.release_between_desktop_commands()
    path.write_text(json.dumps({**signed, "signature": "invalid"}), encoding="utf-8")
    with pytest.raises(PermissionError):
        cmd("follow-up", observation_file=path, observation_event_id=None, query="Any changes?")
    path.write_text(json.dumps(signed), encoding="utf-8")
    updated = cmd("follow-up", observation_file=path, observation_event_id=None, query="Any changes?")
    assert len(updated["model_calls"]) == 2 and updated["status"] == "slice_updated"
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    before = len(calls)
    closed = cmd("finish", report_file=report_path)
    assert closed["publication"] == closed["publication_receipt"]["decision"] == "not_requested"
    assert closed["outcome_verification"] == "unverified_claim"
    assert closed["publication_receipt"]["application_verification"] == {"state": "not_verified", "credited": False}
    assert cmd("finish", report_file=report_path) == closed
    report_path.write_text(json.dumps({**report, "result": "changed"}), encoding="utf-8")
    with pytest.raises(ValueError, match="task_result_already_recorded"):
        cmd("finish", report_file=report_path)
    assert len(calls) == before
    assert calls.count("era_fa_write_v1") == 1
    with pytest.raises(ValueError, match="use_new_task_key"):
        cmd("ask")
    cmd("ask", key="again")
    assert cmd("interrupt", key="again")["receipt"]["task_state"] == "interrupted"
    assert cmd("status")["status"] == "OFF"
    with StandaloneSession(cfg) as owner:
        with pytest.raises((ValueError, PermissionError)):
            owner.open_task("inactive", "No active client", deadline=time.time() + 180)


def _shutdown_expiry(installation, tmp_path):
    cfg, _, _ = installation
    with StandaloneSession(cfg) as owner:
        owner.start("turn", "project", tmp_path, client="codex-era-terminal", build="test")
        owner.open_task("active", "A test task", deadline=time.time() + 180)
        owner.open_task("expired", "An old task", deadline=time.time() + 180)
        with owner.service.db:
            owner.service.db.execute("UPDATE standalone_task_limits SET deadline=1 WHERE task_key='expired'")
        assert {entry["task_key"]: entry["state"] for entry in owner.status()["tasks"]} == {"active": "running", "expired": "expired"}
        with pytest.raises(RuntimeError, match="expired"):
            owner.query("expired")
        owner.close()
    with StandaloneSession(cfg) as owner:
        assert not owner.status()["tasks"]
        assert owner.direct._task("active")[4] == owner.direct._task("expired")[4] == "interrupted"
        owner.start("net", "project", tmp_path, client="network", build="test")
        owner.open_task("active-network", "Network task", deadline=time.time() + 180)
        with pytest.raises(RuntimeError, match="before_switch"):
            owner.start("local", "project", tmp_path, client="codex-era-terminal", build="test")
        owner.direct.close("active-network")
        owner.close()


if __name__ == "__main__":
    assert os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") == "yes"
    _exercise(Path(sys.argv[2]), sys.argv[1])
