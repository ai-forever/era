"""Exercise the installer boundary without installing packages or accessing a database."""

import json
import subprocess
import sys
from unittest.mock import Mock

import pytest

from era_bundle import cli, offline
from era.hosts import terminal_cli


@pytest.fixture
def kit(tmp_path, monkeypatch):
    root = tmp_path / "kit"
    root.mkdir()
    (root / cli.MANIFEST).touch()
    monkeypatch.setattr(cli, "ROOT", root)
    monkeypatch.setattr(cli, "check_host", lambda: "windows-x64")
    monkeypatch.setattr(cli, "verify", Mock())
    monkeypatch.setattr(cli.os, "umask", Mock())
    monkeypatch.setattr(sys, "argv", ["install.py", "--venv", str(tmp_path / "env"), "--data-root", str(tmp_path / "data"), "--namespace", "team"])
    return root


def test_missing_kit_explains_source_build(kit, capsys):
    (kit / cli.MANIFEST).unlink()
    with pytest.raises(SystemExit):
        cli.main()
    assert "build the kit" in capsys.readouterr().err


@pytest.mark.parametrize(
    "option",
    ["--namespace= ", "--max-output-tokens=0", "--context-tokens=8192", "--proxy-url=", "--proxy-env=", "--verifier-effort=", "--venv=relative"],
)
def test_invalid_input_before_install(kit, option, monkeypatch, capsys):
    install = Mock()
    monkeypatch.setattr(cli, "install_fresh", install)
    sys.argv.append(option)
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert option.partition("=")[0] in capsys.readouterr().err
    install.assert_not_called()


def test_leading_dashes_survive_setup(kit, monkeypatch):
    for key in ("HOST", "DBNAME", "USER", "PASSWORD"):
        monkeypatch.setenv("ERA_PG_" + key, "test")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b""))
    monkeypatch.setattr(offline.subprocess, "run", run)
    sys.argv.extend(["--namespace=-sales", "--worker-model=-worker"])
    cli.main()
    command = run.call_args.args[0]
    assert "--namespace=-sales" in command and "--worker-model=-worker" in command
    assert not any(arg.startswith("--proxy-url") for arg in command)


@pytest.fixture
def database(monkeypatch):
    for key in ("HOST", "DBNAME", "USER", "PASSWORD"):
        monkeypatch.setenv("ERA_PG_" + key, "private-db-value")


@pytest.mark.parametrize("json_mode", [True, False])
@pytest.mark.parametrize("stage", ["venv", "pip", "setup"])
def test_failed_child_does_not_expose_command_or_output(kit, database, monkeypatch, capsys, json_mode, stage):
    def run(command, **kwargs):
        assert kwargs["capture_output"] and kwargs["check"]
        if stage in command:
            raise subprocess.CalledProcessError(1, command, output=b"private-db-value", stderr=b"proxy-password")
        return subprocess.CompletedProcess(command, 0, b"progress\n")

    monkeypatch.setattr(offline.subprocess, "run", run)
    sys.argv.append("--proxy-url=https://user:proxy-password@proxy.invalid")
    if json_mode:
        sys.argv.append("--json")
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    out, err = capsys.readouterr()
    for value in ("proxy-password", "private-db-value", "Traceback", "proxy.invalid"):
        assert value not in out + err
    assert stage + " failed" in out + err
    assert not (kit.parent / "env").exists()
    if json_mode:
        assert json.loads(out)["status"] == "failed"


@pytest.mark.parametrize("json_mode", [True, False])
def test_install_output(kit, database, monkeypatch, capsys, json_mode):
    monkeypatch.setattr(offline.subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, b"progress\n")))
    if json_mode:
        sys.argv.append("--json")
    cli.main()
    out, err = capsys.readouterr()
    assert ("progress" in out) == (not json_mode)
    assert json.loads(out if json_mode else out.splitlines()[-1])["status"] == "installed"
    assert not err


@pytest.mark.parametrize("bad", ["--proxy-typo=hidden-value", "--backend=hidden-value", "--context-tokens=hidden-value"])
def test_json_parse_error_hides_argument_values(kit, capsys, bad):
    sys.argv.extend([bad, "--json"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    out, err = capsys.readouterr()
    assert json.loads(out)["status"] == "failed"
    assert "hidden-value" not in out + err


def test_check_still_only_verifies_host_and_kit(kit, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["install.py", "--check"])
    monkeypatch.delenv("ERA_PG_PASSWORD", raising=False)
    cli.main()
    assert json.loads(capsys.readouterr().out)["status"] == "host_supported"
    cli.verify.assert_called_once_with(kit, host="windows-x64")


@pytest.mark.parametrize("ready", [True, False])
def test_optional_mcp_probe(monkeypatch, capsys, ready):
    monkeypatch.setattr(terminal_cli, "doctor", lambda *a, **kw: {"status": "OFFLINE_VALIDATED"})
    monkeypatch.setattr(terminal_cli, "mcp_import_ready", lambda: ready)
    monkeypatch.setattr(sys, "argv", ["era-terminal", "doctor", "--config", "test", "--offline", "--check-mcp"])
    assert terminal_cli.main() == (0 if ready else 2)
    assert ("OFFLINE_VALIDATED" if ready else "INCOMPLETE") in capsys.readouterr().out
