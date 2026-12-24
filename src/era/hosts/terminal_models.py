"""Owner commands for model configuration: pending configs, authentication status and login."""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys

from ..experience.memory_readiness import strict_json
from ..foundation.runtime_io import external_path, write_new_json as _write_new
from ..models.model_configuration import normalize_model_configuration
from .terminal_profile import CONFIG_SCHEMA, VERSION, _sha, assert_configuration_idle, load_config


def configure_models(
    config_path: str | Path,
    *,
    model_backend: str,
    owner_request_id: str,
    output: str | Path,
    provider_config: dict | None = None,
    role_models: dict | None = None,
    fa_model: str | None = None,
    context_tokens: int | None = None,
    max_output_tokens: int | None = None,
) -> dict:
    """Owner command: create a pending config, never mutate a running session.

    The caller must have a direct owner instruction. A request ID records that
    intent; it is not authentication against hostile code with the same OS user.
    Reconnect uses the new file only after existing tasks/calls are closed.
    """
    if not isinstance(owner_request_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", owner_request_id):
        raise ValueError("explicit_owner_request_id_required")
    raw = strict_json(external_path(config_path).read_text("utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("unsupported_terminal_config")
    standalone = raw.get("schema") == "era-standalone-session-v1"
    config = load_model_settings(config_path) if standalone else load_config(config_path)
    assert_configuration_idle({**config, "journal_dir": config["journal_root"]} if standalone else config)
    destination = external_path(output)
    if destination.exists() or not destination.parent.is_dir() or not destination.is_relative_to(Path(config["data_root"])):
        raise ValueError("new_config_path_inside_data_root_required")
    settings = normalize_model_configuration(
        {
            "model_backend": model_backend,
            # A new backend never inherits the previous endpoint or model route.
            "provider_config": provider_config or {},
            "role_models": role_models or {},
            "fa_model": fa_model,
            "context_tokens": context_tokens if context_tokens is not None else config.get("context_tokens"),
            "max_output_tokens": max_output_tokens if max_output_tokens is not None else config.get("max_output_tokens"),
        }
    )
    if (
        settings["model_backend"] == "codex"
        and "codex_home" not in settings["provider_config"]
        and not settings["provider_config"].get("codex_use_existing_login")
    ):
        codex_home = external_path(Path(config["data_root"]) / "codex-fa")
        codex_home.mkdir(exist_ok=True)
        settings["provider_config"]["codex_home"] = str(codex_home)
    next_value = dict(config)
    previous = Path(config_path).resolve()
    next_value.update(
        settings,
        schema=CONFIG_SCHEMA,
        product_version=VERSION,
        configuration_change={
            "owner_request_id": owner_request_id,
            "previous_config": str(previous),
            "previous_sha256": _sha(previous.read_bytes()),
            "activation": "reconnect_after_task_closure",
        },
    )
    # No pointer replacement: an existing MCP process retains its original
    # validated configuration and role/model identity throughout its task.
    if standalone:
        if destination.parent != Path(config["data_root"]) or "worker" not in settings["role_models"]:
            raise ValueError("standalone_pending_config_requires_worker_and_owner_root")
        next_value = {**raw, "model_configuration": settings, "configuration_change": next_value["configuration_change"]}
    _write_new(destination, next_value)
    return {
        "status": "pending_reconnect",
        "current_config": str(previous),
        "pending_config": str(destination),
        "model_backend": settings["model_backend"],
        "role_models": settings["role_models"],
        "active_configuration_changed": False,
        "active_codex_model_changed": False,
        "required_action": "close_existing_tasks_then_reconnect_with_pending_config",
        "provider_calls": 0,
    }


def load_model_settings(config_path: str | Path) -> dict:
    """Read either product entry configuration without opening mutable memory."""
    path = external_path(config_path)
    value = strict_json(path.read_text("utf-8-sig"))
    if isinstance(value, dict) and value.get("schema") == "era-standalone-session-v1":
        root = external_path(value["data_root"])
        if path.parent != root:
            raise ValueError("standalone_root_binding_mismatch")
        from ..core.decision_policy import memory_mode

        mode = value.get("memory_mode", "bastion")
        if not isinstance(mode, str):
            raise ValueError("invalid_memory_mode")
        settings = normalize_model_configuration(value["model_configuration"])
        return {**value, **settings, "memory_mode": memory_mode(mode), "runtime_python": sys.executable}
    return load_config(path)


def authentication_info(config_path: str | Path) -> dict:
    """Only local presence and names; never read or print credential values."""
    config = load_model_settings(config_path)
    backend = config.get("model_backend")
    provider = config.get("provider_config", {})
    if backend == "codex":
        from ..models.model_transport import CodexModelTransport

        home = CodexModelTransport(config).home
        return {
            "model_backend": backend,
            "codex_home": str(home),
            "local_auth_file_present": (home / "auth.json").is_file(),
            "authenticated": None,
            "account_access_checked": False,
            "next_command": [config["runtime_python"], "-m", "era.hosts.terminal_cli", "login", "--config", str(Path(config_path).resolve())],
            "credential_values_read": False,
            "provider_calls": 0,
        }
    if backend in {"openrouter", "openai-compatible"}:
        name = provider.get("api_key_env")
        return {
            "model_backend": backend,
            "api_key_env": name,
            "environment_variable_present": bool(name and name in os.environ),
            "authenticated": None,
            "account_access_checked": False,
            "credential_values_read": False,
            "provider_calls": 0,
        }
    raise ValueError("model_backend_required")


def run_codex_login(executable: str, home: Path | None, *, private_key_env: str | None = None) -> int:
    """Run the installed Codex CLI login for one Codex home; return its exit code."""
    import subprocess
    from ..models.codex_environment import codex_environment
    from ..models.model_environment import find_model_executable

    located = find_model_executable(executable)
    if located is None:
        raise ValueError("codex_executable_not_found")
    if home is None:
        raise ValueError("codex_home_unavailable")
    home.mkdir(parents=True, exist_ok=True)
    # The CLI owns its usual authentication; Era never copies or parses auth.
    environment = codex_environment(home, "login", private_key_env=private_key_env)
    return subprocess.run([located, "login"], env=environment, check=False).returncode


def login(config_path: str | Path) -> dict:
    """Explicit interactive owner action through the installed Codex CLI."""
    config = load_model_settings(config_path)
    if config.get("model_backend") != "codex":
        return authentication_info(config_path)
    provider = config["provider_config"]
    from ..models.model_transport import CodexModelTransport

    home = CodexModelTransport(config).home
    if not provider.get("codex_use_existing_login") and ((home / "config.toml").exists() or (home / "hooks.json").exists()):
        raise ValueError("codex_fa_home_has_unrelated_configuration")
    code = run_codex_login(provider.get("codex_executable", "codex"), home)
    return {
        "status": "login_command_completed" if code == 0 else "login_command_failed",
        "exit_code": code,
        "codex_home": str(home),
        "credentials_copied": False,
        "model_access_checked": False,
        "provider_calls": 0,
    }
