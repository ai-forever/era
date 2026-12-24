"""Configure, operate and inspect an Era installation."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import sys
import time

from ..cli.arguments import build_parser, _model_options
from ..models.model_configuration import normalize_model_configuration
from ..foundation.runtime_io import external_path, io_path as _io_path, write_new_json as _write_new, is_sha256
from .terminal_profile import CONFIG_SCHEMA, VERSION, _sha, load_config, namespace_dir, runtime_settings_report

# Imported names are re-exported: they are this module's public surface.
from ..cli.arguments import _model_arguments as _model_arguments, _apply_proxy_options as _apply_proxy_options, _proxy_arguments as _proxy_arguments
from .terminal_doctor import doctor, mcp_import_ready
from .terminal_import import import_memory
from .terminal_models import authentication_info, configure_models, load_model_settings, login
from .terminal_profile import assert_configuration_idle as assert_configuration_idle


def _initialize_empty_memory(root: Path, namespace: str, *, withdrawal: dict | None = None) -> tuple[Path, str]:
    """Create this run's own empty state using the existing admitted-memory schema."""
    from ..core.card_contract import SCHEMA, RELEVANCE_POLICY, digest, validate_query_catalog
    from era.retrieval.query_selection import POLICY_REVISION

    revision = ("withdrawn-" if withdrawal else "initial-") + secrets.token_hex(16)
    location = root / "memory" / (revision if withdrawal else "initial")
    _io_path(location).mkdir(parents=True, exist_ok=False)
    source: dict = {"schema": "era-card-export-v1", "snapshot_id": namespace + ":" + revision, "cards": []}
    if withdrawal:
        source["withdrawal"] = withdrawal
    _write_new(location / "source.json", source)
    source_sha256 = _sha(_io_path(location / "source.json").read_bytes())
    review: dict = {
        "schema": "era-query-card-review-manifest-v2",
        "revision": revision,
        "reviewer": "owner-withdrawal" if withdrawal else "terminal-init",
        "namespace": namespace,
        "source_sha256": source_sha256,
        "eligible_versions": {},
        "reviews": [],
    }
    _write_new(location / "review.json", review)
    instant = time.time()
    memory = {
        "schema": "era-query-catalog-v2",
        "revision": revision,
        "built_as_of": instant,
        "namespace": namespace,
        "policy_versions": {"selector": POLICY_REVISION, "card_contract": SCHEMA, "relevance": RELEVANCE_POLICY, "admission": "era-query-catalog-admission-v1"},
        "eligible_versions": {},
        "source_eligible_versions": {},
        "source": {"snapshot_id": source["snapshot_id"], "sha256": source_sha256},
        "review_manifest_sha256": digest(review),
        "reviewer": review["reviewer"],
        "cards": [],
        "held_for_review": [],
        "counts": {"source": 0, "admitted_new_versions": 0, "held_for_review": 0},
        "all_source_cards_migrated": False,
    }
    validate_query_catalog(memory, now=instant, namespace=namespace)
    path = location / "materials.json"
    _write_new(path, memory)
    return path, _sha(_io_path(path).read_bytes())


def initialize(
    data_root: str | Path,
    namespace: str,
    *,
    interpreter: str | Path | None = None,
    fa_model: str | None = None,
    allow_empty: bool | None = None,
    context_tokens: int | None = None,
    max_output_tokens: int | None = None,
    model_backend: str | None = None,
    provider_config: dict | None = None,
    role_models: dict | None = None,
) -> dict:
    """Create a private terminal profile and bind initial memory, namespace and model settings."""
    models = normalize_model_configuration(
        {
            "model_backend": model_backend,
            "provider_config": provider_config or {},
            "role_models": role_models or {},
            "fa_model": fa_model,
            "context_tokens": context_tokens,
            "max_output_tokens": max_output_tokens,
        },
        allow_incomplete=True,
    )
    root = external_path(data_root)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", namespace):
        raise ValueError("invalid_terminal_namespace")
    # Keep a virtual environment's interpreter path: resolving its symlink can
    # select system Python, where this installed package is unavailable.
    python = Path(interpreter or sys.executable).absolute()
    if not python.is_file():
        raise ValueError("interpreter_not_found")
    journal = root / "session-journals"
    key_path = namespace_dir(journal, namespace) / "host.key"
    value = {
        "schema": CONFIG_SCHEMA,
        "product_version": VERSION,
        "namespace": namespace,
        "data_root": str(root),
        "journal_dir": str(journal),
        "runtime_root": str(root / "runtime"),
        "host_key_path": str(key_path),
        "runtime_python": str(python),
        "memory_path": None,
        "memory_sha256": None,
        "memory_pointer_path": None,
        # Normal setup starts empty. Explicit False retains strict admission for
        # callers that require existing materials before the first query.
        "allow_empty_memory": True if allow_empty is None else bool(allow_empty),
        "profile": "query-only",
        "learning": False,
        "environment_tools": False,
        "retrieval": "fa",
        **models,
    }
    from ..storage import pg

    pg.check_connection()
    # Never reuse an old root/key or overwrite an existing installation.
    _io_path(root).mkdir(parents=True, exist_ok=False)
    if models["model_backend"] == "codex" and "codex_home" not in models["provider_config"] and not models["provider_config"].get("codex_use_existing_login"):
        codex_home = root / "codex-fa"
        _io_path(codex_home).mkdir()
        models["provider_config"]["codex_home"] = str(codex_home)
    _io_path(key_path.parent).mkdir(parents=True)
    _io_path(root / "runtime").mkdir()
    with os.fdopen(os.open(_io_path(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(secrets.token_bytes(32))
    memory_path, memory_sha256 = _initialize_empty_memory(root, namespace)
    value.update(memory_path=str(memory_path), memory_sha256=memory_sha256)
    config_path = root / "terminal.json"
    _write_new(config_path, value)
    return {
        "status": "configured_not_qualified",
        "config": str(config_path),
        "namespace": namespace,
        "paid_calls": 0,
        "memory_imported": False,
        "memory_created": True,
        "live_revocations": False,
    }


def mcp_configuration(config_path: str | Path, *, windows_wsl: bool = False, wsl_distro: str | None = None, wsl_user: str | None = None) -> dict:
    """Build an MCP launcher configuration for an activated profile on the current system or WSL."""
    config = load_config(config_path)
    if not config.get("host_binding"):
        raise ValueError("owner_session_activation_required")
    if windows_wsl:
        if any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value) for value in (wsl_distro, wsl_user)):
            raise ValueError("explicit_wsl_distribution_and_user_required")
        paths = (config["runtime_python"], str(config_path), config["data_root"], config["journal_dir"], config["runtime_root"])
        if any(not isinstance(value, str) or not value.startswith("/") or "\\" in value for value in paths):
            raise ValueError("wsl_requires_absolute_posix_paths")
        return {
            "mcpServers": {
                "era": {
                    "command": "wsl.exe",
                    "args": [
                        "-d",
                        wsl_distro,
                        "-u",
                        wsl_user,
                        "--",
                        "env",
                        "PYTHONDONTWRITEBYTECODE=1",
                        config["runtime_python"],
                        "-m",
                        "era.hosts.terminal_cli",
                        "serve",
                        "--config",
                        str(Path(config_path).resolve()),
                    ],
                }
            }
        }
    if wsl_distro is not None or wsl_user is not None:
        raise ValueError("windows_wsl_mode_required")
    return {
        "mcpServers": {
            "era": {
                "command": config["runtime_python"],
                "args": ["-m", "era.hosts.terminal_cli", "serve", "--config", str(Path(config_path).resolve())],
                "env": {"PYTHONDONTWRITEBYTECODE": "1"},
            }
        }
    }


def activate(config_path: str | Path, *, session_id: str, project_id: str, project_path: str | Path, client: str, build: str, output: str | Path) -> dict:
    """Owner explicitly binds one stable session; this is not automatic hooks."""
    config = load_config(config_path)
    destination = external_path(output)
    if destination.exists() or not destination.is_relative_to(Path(config["data_root"])):
        raise ValueError("new_config_path_inside_data_root_required")
    if not destination.parent.is_dir():
        raise ValueError("config_parent_missing")
    if not Path(project_path).expanduser().is_absolute():
        raise ValueError("absolute_project_path_required")
    from .terminal_service import create_service

    service = create_service(config)
    try:
        session = service.activate(session_id, project_id, project_path, client, build, ["era-query-v2"], learning=False)
    finally:
        service.close()
    binding = {"session_id": session_id, "project_id": project_id, "project_path": session["project_path"], "client": client, "build": build}
    _write_new(destination, {**config, "host_binding": binding})
    return {
        "status": "LIMITED",
        "config": str(destination),
        "session_id": session_id,
        "project_id": project_id,
        "automatic_client_hooks": False,
        "live_client_qualified": False,
        "paid_calls": 0,
    }


def publication_command(
    config_path: str | Path,
    *,
    operation_id: str,
    output: str | Path | None = None,
    target_config: str | Path | None = None,
    expected_previous_sha256: str | None = None,
    rollback: bool = False,
    recover: bool = False,
    withdrawal_reason: str | None = None,
) -> dict:
    """Run publication, recovery or rollback for the specified operation and memory pointer."""
    config = load_config(config_path)
    destination = external_path(output) if output else None
    if destination and (destination.exists() or not destination.parent.is_dir() or not destination.is_relative_to(Path(config["data_root"]))):
        raise ValueError("new_config_path_inside_data_root_required")
    if not config.get("memory_pointer_path") and destination is None:
        raise ValueError("new_pointer_config_output_required")
    from ..experience.memory_publication import publish_memory, recover_publication

    if withdrawal_reason is not None:
        if not is_sha256(expected_previous_sha256) or not withdrawal_reason.strip() or target_config or recover or rollback:
            raise ValueError("invalid_withdrawal")
        path, sha = _initialize_empty_memory(
            Path(config["data_root"]), config["namespace"], withdrawal={"previous_sha256": expected_previous_sha256, "reason": withdrawal_reason.strip()}
        )
        target_config = import_memory(config_path, path, path.parent / "source.json", path.parent / "review.json", sha)["config"]
    if recover:
        result = recover_publication(config, operation_id)
        pointer = str(Path(config["data_root"]) / "memory-current.json")
    else:
        if target_config is None:
            raise ValueError("publication_target_required")
        result = publish_memory(
            config, load_config(target_config), expected_previous_sha256=expected_previous_sha256, operation_id=operation_id, rollback=rollback
        )
        pointer = result["pointer_path"]
    if destination:
        _write_new(destination, {**config, "memory_pointer_path": config.get("memory_pointer_path") or pointer})
        result["config"] = str(destination)
    else:
        result["config"] = str(Path(config_path).resolve())
    return result


def main(argv: list[str] | None = None) -> int:
    """Dispatch a terminal command and return the process status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timings:
        from ..foundation.operation_metrics import enable_stderr

        enable_stderr()
    try:
        if args.command == "init":
            result = initialize(args.data_root, args.namespace, interpreter=args.interpreter, **_model_options(args))
        elif args.command == "setup":
            from .standalone_session import initialize as setup_session

            options = _model_options(args)
            normalized = normalize_model_configuration(options)
            if not normalized["role_models"].get("worker"):
                raise ValueError("standalone_worker_model_required")
            result = setup_session(args.data_root, args.namespace, dict(normalized), memory_mode=args.memory_mode)
        elif args.command in {"hold-publication", "release-expired-desktop", "switch-memory-mode"}:
            from .standalone_session import StandaloneSession

            with StandaloneSession(args.config) as owner:
                try:
                    if args.command == "switch-memory-mode":
                        result = owner.switch_memory_mode(args.memory_mode)
                    elif args.command == "release-expired-desktop":
                        from era.hosts.desktop_expiry import recover

                        result = recover(owner, args.session_id, args.task_key, args.owner_key_file)
                    else:
                        if not owner.binding or owner.binding["session_id"] != args.session_id:
                            raise ValueError("publication_hold_session_mismatch")
                        result = owner.isolate_failed_publication(args.task_key, owner_key_file=args.owner_key_file)
                finally:
                    owner.release_between_desktop_commands()
        elif args.command == "chat":
            from .terminal_chat import main as chat_main

            forwarded = ["--config", args.config, "--codex-executable", args.codex_executable, "--turn-timeout-s", str(args.turn_timeout_s)]
            for flag in ("project", "worker_home"):
                if getattr(args, flag):
                    forwarded += ["--" + flag.replace("_", "-"), getattr(args, flag)]
            if args.login_worker:
                forwarded.append("--login-worker")
            if args.worker_use_existing_login:
                forwarded.append("--worker-use-existing-login")
            if args.resume:
                forwarded.append("--resume")
            for flag in ("inspect_turn", "resolve_turn", "confirm_worker_stopped"):
                if getattr(args, flag):
                    forwarded.append("--" + flag.replace("_", "-"))
            return chat_main(forwarded)
        elif args.command == "configure":
            result = configure_models(args.config, owner_request_id=args.owner_request_id, output=args.output, **_model_options(args))
        elif args.command == "codex-profile":
            from .codex_profile import create_profile

            worker = {}
            if args.era_config:
                worker = load_model_settings(args.era_config).get("role_models", {}).get("worker", {})
            if args.worker_model:
                worker = {"model": args.worker_model}
            if args.worker_effort:
                worker["reasoning_effort"] = args.worker_effort
            result = create_profile(
                args.mcp_config,
                args.codex_home,
                forward_bound=args.forward_bound,
                binding=args.binding,
                path_mapping=args.path_mapping,
                tool_output_token_limit=args.tool_output_token_limit,
                worker_model=worker.get("model"),
                worker_reasoning_effort=worker.get("reasoning_effort"),
            )
        elif args.command == "doctor":
            result = doctor(args.config, package_root=args.package_root)
            if args.check_mcp:
                result["mcp_import_ready"] = mcp_import_ready()
                if not result["mcp_import_ready"]:
                    result["status"] = "INCOMPLETE"
        elif args.command == "auth-info":
            result = authentication_info(args.config)
        elif args.command == "login":
            result = login(args.config)
        elif args.command == "import-memory":
            result = import_memory(args.config, args.input, args.source, args.review_manifest, args.expected_sha256)
        elif args.command == "mcp-config":
            output = external_path(args.output)
            _write_new(output, mcp_configuration(args.config, windows_wsl=args.windows_wsl, wsl_distro=args.wsl_distro, wsl_user=args.wsl_user))
            result = {"status": "configuration_created_not_qualified", "output": str(output), "paid_calls": 0}
        elif args.command == "activate":
            result = activate(
                args.config,
                session_id=args.session_id,
                project_id=args.project_id,
                project_path=args.project_path,
                client=args.client,
                build=args.build,
                output=args.output,
            )
        elif args.command in {"publish-memory", "rollback-memory", "recover-publication", "withdraw-memory"}:
            previous = getattr(args, "expected_previous_sha256", None)
            if previous == "none":
                previous = None
            elif previous is not None and not is_sha256(previous):
                raise ValueError("invalid_previous_memory_hash")
            result = publication_command(
                args.config,
                operation_id=args.operation_id,
                output=args.output_config,
                target_config=getattr(args, "target_config", None),
                expected_previous_sha256=previous,
                rollback=args.command == "rollback-memory",
                recover=args.command == "recover-publication",
                withdrawal_reason=getattr(args, "reason", None),
            )
        else:
            config = load_config(args.config)
            if not runtime_settings_report(config)["configured"]:
                raise ValueError("terminal_runtime_configuration_incomplete")
            # Serving belongs to the explicit product factory, never generic
            # autonomy_mcp's mutable default. Offline commands never import it.
            from .terminal_mcp import serve

            return serve(config)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 2 if result.get("status") in {"INCOMPLETE", "login_command_failed"} else 0
    except (OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError) as exc:
        reason = str(exc)
        safe = reason if reason.replace(":", "").replace("_", "").isalnum() else "terminal_operation_failed"
        if re.fullmatch(r"era_postgres_configuration_missing:ERA_PG_[A-Z_]+(?:,ERA_PG_[A-Z_]+)*", reason):
            safe = reason
        print(json.dumps({"status": "FAILED", "reason": safe, "error_type": type(exc).__name__}, ensure_ascii=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
