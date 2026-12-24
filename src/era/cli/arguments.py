"""Build the CLI independently of the owner, model transport and databases."""

from argparse import Namespace
import argparse
from pathlib import Path
from ..experience.memory_readiness import strict_json
from ..models.model_configuration import EFFORTS
from ..models.model_registry import backend_names
from ..hosts.session_contracts import CODEX_DEFAULT_MODELS, MAX_TASK_SECONDS


def _proxy_arguments(command: argparse.ArgumentParser) -> None:
    choice = command.add_mutually_exclusive_group()
    choice.add_argument("--proxy-url", help="Explicit HTTP/HTTPS proxy without embedded credentials")
    choice.add_argument("--proxy-env", help="Environment variable containing the proxy URL")
    choice.add_argument("--no-proxy", action="store_true", help="Clear the explicit proxy setting")


def _apply_proxy_options(provider: dict, args: Namespace) -> dict:
    """Apply an explicit owner choice without reading proxy credentials."""
    if args.no_proxy or args.proxy_url is not None or args.proxy_env is not None:
        provider.pop("proxy_url", None)
        provider.pop("proxy_env", None)
    if args.proxy_url is not None:
        provider["proxy_url"] = args.proxy_url
    if args.proxy_env is not None:
        provider["proxy_env"] = args.proxy_env
    return provider


def _model_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--model-backend", choices=backend_names())
    command.add_argument("--provider-config", help="JSON file containing non-secret provider options")
    command.add_argument("--fa-model")
    command.add_argument("--fa-effort", choices=EFFORTS)
    command.add_argument("--worker-model")
    command.add_argument("--worker-effort", choices=EFFORTS)
    command.add_argument("--verifier-model", help="Override the verifier model independently of FA and worker")
    command.add_argument("--verifier-effort", choices=EFFORTS)
    command.add_argument("--base-url")
    command.add_argument("--api-key-env")
    _proxy_arguments(command)
    command.add_argument("--codex-executable")
    command.add_argument("--codex-home")
    command.add_argument("--codex-use-existing-login", action="store_true", help="Use the current Codex login with isolated per-process Era settings")
    command.add_argument(
        "--codex-reuse-process", action="store_true", help="Reuse a Codex process within this owner and open a separate conversation for each call"
    )
    command.add_argument("--request-timeout-s", type=float)
    command.add_argument("--context-tokens", type=int)
    command.add_argument("--max-output-tokens", type=int)


def _model_options(args: Namespace) -> dict:
    provider = strict_json(Path(args.provider_config).read_text("utf-8-sig")) if args.provider_config else {}
    if not isinstance(provider, dict):
        raise ValueError("invalid_provider_config")
    _apply_proxy_options(provider, args)
    if args.codex_use_existing_login:
        provider["codex_use_existing_login"] = True
    if getattr(args, "codex_reuse_process", False):
        provider["codex_reuse_process"] = True
    for name in ("base_url", "api_key_env", "codex_executable", "codex_home"):
        if getattr(args, name) is not None:
            provider[name] = getattr(args, name)
    if args.request_timeout_s is not None:
        provider["timeout_s"] = args.request_timeout_s
    roles = {}
    for role in ("fa", "worker", "verifier"):
        model, effort = getattr(args, role + "_model"), getattr(args, role + "_effort")
        if model is None and effort is not None:
            if args.model_backend != "codex" or role == "verifier":
                raise ValueError("role_model_required_with_effort")
            model = CODEX_DEFAULT_MODELS[role]
        if model:
            roles[role] = {"model": model}
            if effort is not None:
                roles[role]["reasoning_effort"] = effort
    return {
        "model_backend": args.model_backend,
        "provider_config": provider,
        "role_models": roles,
        "context_tokens": args.context_tokens,
        "max_output_tokens": args.max_output_tokens,
    }


def build_parser() -> argparse.ArgumentParser:
    """Return a fresh parser using providers registered for the current host."""
    parser = argparse.ArgumentParser(description="Set up Era and inspect offline readiness")
    parser.add_argument("--timings", action="store_true", help="Write structured stage durations and hashed operation IDs to stderr")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--data-root", required=True)
    init.add_argument("--namespace", required=True)
    init.add_argument("--python", dest="interpreter")
    _model_arguments(init)
    setup = commands.add_parser("setup", help="Create a standalone owner with an empty, writable memory")
    setup.add_argument("--data-root", required=True)
    setup.add_argument("--namespace", required=True)
    setup.add_argument(
        "--memory-mode",
        type=str.lower,
        choices=("bastion", "anarchy", "solo"),
        default="bastion",
        help="Owner memory policy: full review, FA classification only, or FA admission and search",
    )
    _model_arguments(setup)
    switch = commands.add_parser("switch-memory-mode", help="Change a standalone owner's memory policy between tasks")
    switch.add_argument("--config", required=True, help="Path to owner-session.json")
    switch.add_argument("--memory-mode", "--mode", type=str.lower, choices=("bastion", "anarchy", "solo"), required=True)
    hold = commands.add_parser("hold-publication", help="Hold an unfinished publication using its core receipts")
    hold.add_argument("--config", required=True)
    hold.add_argument("--session-id", required=True)
    hold.add_argument("--task-key", required=True)
    hold.add_argument("--owner-key-file", help="Required to hold a report rejected before dispatch")
    expired = commands.add_parser("release-expired-desktop", help="Release an expired chat task using its owner binding and receipts")
    expired.add_argument("--config", required=True)
    expired.add_argument("--session-id", required=True)
    expired.add_argument("--task-key", required=True)
    expired.add_argument("--owner-key-file", required=True)
    chat = commands.add_parser("chat", help="Use Era in a Codex terminal and choose models in chat")
    chat.add_argument("--config", required=True)
    chat.add_argument("--project")
    chat.add_argument("--worker-home")
    chat.add_argument("--codex-executable", default="codex")
    authentication = chat.add_mutually_exclusive_group()
    authentication.add_argument("--login-worker", action="store_true")
    authentication.add_argument("--worker-use-existing-login", action="store_true")
    chat.add_argument("--resume", action="store_true")
    chat.add_argument("--inspect-turn", action="store_true")
    chat.add_argument("--resolve-turn", action="store_true")
    chat.add_argument("--confirm-worker-stopped", action="store_true")
    chat.add_argument("--turn-timeout-s", type=float, default=MAX_TASK_SECONDS, help="Turn deadline in seconds (default and maximum 3600)")
    profile = commands.add_parser("codex-profile", help="Prepare a separate Codex profile without starting the client")
    profile.add_argument("--mcp-config", required=True)
    profile.add_argument("--codex-home", required=True)
    profile.add_argument("--tool-output-token-limit", required=True, type=int)
    profile.add_argument("--forward-bound", action="store_true")
    profile.add_argument("--binding")
    profile.add_argument("--path-mapping")
    profile.add_argument("--era-config", help="Use the worker model selected in this Era configuration")
    profile.add_argument("--worker-model")
    profile.add_argument("--worker-effort", choices=EFFORTS)
    configure = commands.add_parser("configure", help="Prepare an owner-requested model change after active tasks close")
    configure.add_argument("--config", required=True)
    configure.add_argument("--output", required=True)
    configure.add_argument("--owner-request-id", required=True)
    _model_arguments(configure)
    for name in (
        "doctor",
        "auth-info",
        "login",
        "import-memory",
        "mcp-config",
        "activate",
        "serve",
        "publish-memory",
        "withdraw-memory",
        "rollback-memory",
        "recover-publication",
    ):
        command = commands.add_parser(name)
        command.add_argument("--config", required=True)
        if name == "doctor":
            command.add_argument("--offline", required=True, action="store_true")
            command.add_argument("--check-mcp", action="store_true", help="Test the FastMCP import in an isolated interpreter")
            command.add_argument("--package-root")
        elif name == "import-memory":
            command.add_argument("--input", required=True)
            command.add_argument("--source", required=True)
            command.add_argument("--review-manifest", required=True)
            command.add_argument("--expected-sha256", required=True)
        elif name == "mcp-config":
            command.add_argument("--output", required=True)
            command.add_argument("--windows-wsl", action="store_true")
            command.add_argument("--wsl-distro")
            command.add_argument("--wsl-user")
        elif name == "activate":
            for flag in ("session-id", "project-id", "project-path", "client", "build", "output"):
                command.add_argument("--" + flag, required=True)
        elif name in {"publish-memory", "rollback-memory", "recover-publication", "withdraw-memory"}:
            command.add_argument("--operation-id", required=True)
            command.add_argument("--output-config")
            if name != "recover-publication":
                command.add_argument("--reason" if name == "withdraw-memory" else "--target-config", required=True)
                command.add_argument("--expected-previous-sha256", required=True)
    return parser
