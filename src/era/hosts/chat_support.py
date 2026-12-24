"""Chat configuration, worker-home isolation and the single Era tool offered to the worker."""

from __future__ import annotations

import json
from pathlib import Path

from ..foundation.runtime_io import external_path
from ..models.model_environment import existing_codex_home
from .chat_rpc import ChatError
from .session_contracts import QUERY_ONLY_ACTIONS
from .terminal_models import load_model_settings


MAX_USER_INPUT = 128 * 1024
TURN_NOTICE_S = 5 * 60
_APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
_WORKER_DISABLED = ("apps", "plugins", "remote_plugin", "hooks", "memories", "multi_agent", "multi_agent_v2", "skill_search", "skill_mcp_dependency_install")


ERA_TOOL = {
    "type": "function",
    "name": "era_session",
    "description": "Get relevant Era experience and manage this task. No model configuration, owner administration or direct memory writes. Session identity is bound by the host. Do not replace a task answer with this tool's metadata.",
    "inputSchema": {
        "type": "object",
        "required": ["action", "payload"],
        "additionalProperties": False,
        "properties": {"action": {"type": "string", "enum": sorted(QUERY_ONLY_ACTIONS)}, "payload": {"type": "object"}},
    },
}


def _turn_error_code(error: object) -> str:
    """Return a public category without exposing arbitrary provider text."""
    if isinstance(error, dict):
        info = error.get("codexErrorInfo")
        name = next(iter(info), None) if isinstance(info, dict) else info
        known = {
            "contextWindowExceeded",
            "usageLimitExceeded",
            "rateLimitExceeded",
            "unauthorized",
            "httpConnectionFailed",
            "responseStreamConnectionFailed",
            "serverOverloaded",
            "internalServerError",
            "responseTooManyFailedAttempts",
            "responseStreamDisconnected",
        }
        if isinstance(name, str) and name in known:
            return name
        message = error.get("message")
        if isinstance(message, str):
            for term, code in (
                ("unavailable", "backend_unavailable"),
                ("timeout", "backend_timeout"),
                ("rate limit", "rate_limited"),
                ("unauthorized", "authentication_failed"),
            ):
                if term in message.casefold():
                    return code
    return "worker_turn_failed"


def load_chat_config(path: str | Path) -> dict:
    """Read the owner-selected model settings for this chat profile."""
    return load_model_settings(path)


def tool_for_config(config: dict) -> dict:
    """Return the Era tool declaration for the configured query or standalone host."""
    if config.get("schema") != "era-standalone-session-v1":
        from .terminal_actions import QUERY_ACTIONS

        tool = json.loads(json.dumps(ERA_TOOL))
        tool["description"] += " Payload fields (session_id supplied by host; deadline capped to current turn): " + "; ".join(
            action + ": " + QUERY_ACTIONS[action].description for action in sorted(QUERY_ONLY_ACTIONS)
        )
        return tool
    from era.hosts.terminal_host import standalone_tool

    return {"type": "function", **standalone_tool(config.get("memory_mode", "bastion"))}


def _worker_home(config: dict[str, object], selected: str | Path | None, use_existing: bool) -> Path:
    if type(use_existing) is not bool:
        raise ValueError("invalid_worker_use_existing_login")
    if selected:
        path: str | Path | None = selected
    elif use_existing:
        path = existing_codex_home()
    else:
        root = config.get("data_root")
        if not isinstance(root, (str, Path)):
            raise ChatError("invalid_worker_data_root")
        path = Path(root) / "codex-worker"
    if path is None:
        raise ChatError("codex_existing_worker_home_required")
    home = external_path(path)
    if use_existing and not home.is_dir():
        raise ChatError("codex_existing_worker_home_required")
    return home


def _check_worker_home(config: dict[str, object], home: Path, use_existing: bool) -> None:
    """The worker never shares the FA profile, and a managed worker profile starts clean."""
    provider = config.get("provider_config")
    fa_home = (provider.get("codex_home") if isinstance(provider, dict) else None) or Path(str(config["data_root"])) / "codex-fa"
    if home == Path(fa_home).resolve():
        raise ValueError("worker_and_fa_codex_homes_must_differ")
    if not use_existing and ((home / "config.toml").exists() or (home / "hooks.json").exists()):
        raise ValueError("managed_worker_home_has_unrelated_configuration")


def _check_worker_isolation(value: object) -> set[str]:
    config = value.get("config") if isinstance(value, dict) else None
    if not isinstance(config, dict):
        raise ChatError("codex_worker_isolation_not_confirmed")
    expected = {
        "approval_policy": "on-request",
        "sandbox_mode": "workspace-write",
        "web_search": "disabled",
        "notify": [],
        "service_tier": "default",
        "model_provider": "openai",
    }
    features = config.get("features", {})
    if (
        any(config.get(key) != wanted for key, wanted in expected.items())
        or not isinstance(features, dict)
        or features.get("skip_host_skill_discovery") is not True
        or any(features.get(name) is not False for name in _WORKER_DISABLED)
    ):
        raise ChatError("codex_worker_isolation_not_confirmed")
    servers = config.get("mcp_servers", {})
    if not isinstance(servers, dict) or any(not isinstance(server, dict) or server.get("enabled") is not False for server in servers.values()):
        raise ChatError("codex_worker_mcp_not_disabled")
    return set(servers)
