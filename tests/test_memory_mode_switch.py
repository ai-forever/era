"""One owner, one persistent configuration and multiple owner policies, without model calls."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

from era.core.decision_policy import decision_mode, memory_mode
from era.hosts.standalone_session import StandaloneSession, initialize
from era.hosts.terminal_cli import main
from era.hosts.terminal_profile import assert_configuration_idle
from era.models.model_registry import ModelProvider, use_model_provider


def test_switch_parser_and_owner_only_surface():
    from era.cli.arguments import build_parser
    from era.hosts.chat_support import tool_for_config
    from era.hosts.terminal_host import STANDALONE_ACTIONS, standalone_tool

    for mode in ("Bastion", "Solo", "Anarchy"):
        cmd = build_parser().parse_args(["switch-memory-mode", "--config", "owner-session.json", "--mode", mode])
        assert cmd.memory_mode == mode.lower()
        payload = tool_for_config({"schema": "era-standalone-session-v1", "memory_mode": cmd.memory_mode})
        assert payload == {"type": "function", **standalone_tool(cmd.memory_mode)}
        actions = payload["inputSchema"]["properties"]["action"]["enum"]
        assert ("retry_encoding" in actions) == (cmd.memory_mode == "bastion")
        assert "switch_memory_mode" not in actions and "switch-memory-mode" not in actions
    assert "switch_memory_mode" not in STANDALONE_ACTIONS and "switch-memory-mode" not in STANDALONE_ACTIONS


@pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="Disposable PostgreSQL required")
def test_switch_live_owner_reconnect_and_guards(tmp_path):
    # The core root stays bound to one process. This test owns its own process.
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, sys.path)))
    proc = subprocess.run(
        [sys.executable, "-B", __file__, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.returncode == 0, proc.stderr[-2500:]


def _switch_cli(config, target, status):
    output = StringIO()
    with redirect_stdout(output):
        code = main(["switch-memory-mode", "--config", str(config), "--memory-mode", target])
    assert code == status, output.getvalue()
    return json.loads(output.getvalue())


def _guard(owner, target):
    previous = owner.memory_mode
    contents = (owner.root / "owner-session.json").read_bytes()
    with pytest.raises(RuntimeError, match="requires_finished_tasks"):
        owner.switch_memory_mode(target)
    with pytest.raises(ValueError, match="model_change_requires_closed_tasks"):
        assert_configuration_idle({**owner.config, "journal_dir": owner.config["journal_root"]})
    assert owner.memory_mode == previous and (owner.root / "owner-session.json").read_bytes() == contents


def _exercise(tmp):
    class NoCalls:
        def complete(self, *args, **kwargs):
            raise AssertionError("Unexpected provider call")

    roles = ("worker", "fa", "verifier", "condense", "judge", "reviser")
    models = dict(model_backend="offline", role_models={k: {"model": "local-" + k} for k in roles}, context_tokens=262144, max_output_tokens=4096)
    with use_model_provider(ModelProvider("offline", lambda cfg: NoCalls())):
        path = Path(initialize(tmp / "owner", "team", models)["config"])
        original = json.loads(path.read_bytes())
        candidate = path.with_name("pending.json")
        candidate.write_text(json.dumps({**original, "memory_mode": "anarchy"}), encoding="utf-8")
        with StandaloneSession(path) as owner:
            assert owner.memory_mode == "bastion" and owner.direct is None
            for invalid in ("soft", "strict", "", None, 1):
                with pytest.raises(ValueError, match="invalid_memory_mode"):
                    owner.switch_memory_mode(invalid)
            assert json.loads(path.read_bytes()) == original
            assert owner.switch_memory_mode("Solo")["previous_memory_mode"] == "bastion"
            assert owner.direct.mode == owner.memory_mode == "solo"
            assert json.loads(path.read_bytes()) == {**original, "memory_mode": "solo"}
            owner.start("session", "project", tmp, client="codex-era-terminal", build="test")
            owner.open_task("first", "Read a plan", deadline=time.time() + 180)
            with decision_mode("anarchy"), owner._work("first"):
                assert memory_mode() == "solo"
                with pytest.raises(RuntimeError, match="requires_idle_owner"):
                    owner.switch_memory_mode("bastion")
            _guard(owner, "bastion")
            with pytest.raises(RuntimeError, match="requires_finished_tasks"):
                owner.reconfigure(candidate)
            owner.release_between_desktop_commands()

        # Reopening an installation cannot silently adopt a pending mode.
        with pytest.raises(ValueError, match="memory_mode_requires_owner_switch"):
            StandaloneSession(candidate)
        active = path.read_bytes()
        path.write_bytes(candidate.read_bytes())
        try:
            with pytest.raises(RuntimeError, match="requires_finished_tasks"):
                StandaloneSession(path)
        finally:
            path.write_bytes(active)
        assert _switch_cli(path, "anarchy", 2)["reason"] == "standalone_reconfiguration_requires_finished_tasks"
        with StandaloneSession(path) as owner:
            assert owner.status()["memory_mode"] == "solo"
            owner.interrupt_task("first")
            receipt = owner.reconfigure(candidate)
            assert receipt["memory_mode"] == "anarchy" and owner.direct.mode == "anarchy"
            assert owner.binding["session_id"] == "session"
            owner.open_task("second", "Another plan", deadline=time.time() + 180)
            _guard(owner, "solo")
            owner.submit_report("second", outcome="success", result="Read", journal="Read the plan", publish=False)
            with patch("era.hosts.standalone_session.write_json", side_effect=OSError("disk_error")):
                with pytest.raises(OSError, match="disk_error"):
                    owner.switch_memory_mode("solo")
            assert owner.memory_mode == owner.direct.mode == "anarchy"
            assert json.loads(path.read_bytes())["memory_mode"] == "anarchy"
            owner.release_between_desktop_commands()
        result = _switch_cli(path, "Bastion", 0)
        assert result["previous_memory_mode"] == "anarchy" and result["memory_mode"] == "bastion"
        with StandaloneSession(path) as owner:
            assert owner.memory_mode == "bastion" and owner.direct is None
            assert owner.binding["session_id"] == "session"

            class Rollback(Exception):
                pass

            # Controlled journal fixtures exercise durable cross-session and cross-policy guards.
            for state in ("running", "recovery_required", "experience_staged"):
                with pytest.raises(Rollback), owner.service.journal.transaction():
                    owner.service._save_task("old-session", "pending", {}, state)
                    with pytest.raises(RuntimeError, match="requires_finished_tasks"):
                        owner.switch_memory_mode("solo")
                    raise Rollback
            with pytest.raises(Rollback), owner.service.journal.transaction():
                owner.service.db.execute("UPDATE fa_tasks SET state='running' WHERE task_key='first'")
                with pytest.raises(RuntimeError, match="requires_finished_tasks"):
                    owner.switch_memory_mode("solo")
                raise Rollback
            with pytest.raises(Rollback), owner.service.journal.transaction():
                owner.service.db.execute(
                    "CREATE TABLE IF NOT EXISTS network_publications (operation TEXT PRIMARY KEY, task TEXT UNIQUE, request_hash TEXT, receipt TEXT)"
                )
                owner.service.db.execute("INSERT INTO network_publications VALUES('op','pending','hash',NULL)")
                with pytest.raises(RuntimeError, match="requires_resolved_operations"):
                    owner.switch_memory_mode("solo")
                raise Rollback
            # A Desktop report is stored as experience_staged with an explicit terminal reason.
            owner.service._save_task("old-session", "desktop", {"closed_without_learning": "desktop_report_only"}, "experience_staged")
            assert owner.switch_memory_mode("solo")["memory_mode"] == "solo"
            assert owner.direct.mode == "solo" and owner.binding["session_id"] == "session"
            candidate.write_text(json.dumps({**original, "namespace": "other"}), encoding="utf-8")
            with pytest.raises(ValueError, match="identity_mismatch"):
                owner.reconfigure(candidate)
            owner.close()


if __name__ == "__main__":
    assert os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") == "yes"
    _exercise(Path(sys.argv[1]))
