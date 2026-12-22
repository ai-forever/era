"""Create a new isolated Codex profile, optionally with owner-bound Era hooks."""

from collections.abc import Iterable, Mapping
import base64
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
import tomllib


TOOL_OUTPUT_LIMIT_ENV = "ERA_MCP_TOOL_OUTPUT_TOKEN_LIMIT"
TOOL_OUTPUT_REFUSAL = {
    "status": "unavailable",
    "reason": "host_tool_output_limit",
    "materials": [],
    "authorizes_action": False,
    "automatic_retry_permitted": False,
}


def tool_output_charge(text: str) -> int:
    """Conservative bound for this string tool's complete MCP representation.

    Count both text content and the SDK's duplicated structured string, with
    ASCII JSON escaping (never smaller than UTF-8), then reserve 20% of the
    host token limit for serialization overhead. One byte per token is an
    upper bound, not the query service's bytes/4 estimate. No card is sliced.
    """
    envelope = {"content": [{"type": "text", "text": text}], "structuredContent": {"result": text}, "isError": False}
    wire = json.dumps(envelope, ensure_ascii=True).encode("utf-8")
    return (len(wire) * 5 + 3) // 4


def validate_tool_output_limit(value: object) -> int:
    """Check that the positive token limit can contain the complete refusal response."""
    if type(value) is not int or value <= 0:
        raise ValueError("explicit --tool-output-token-limit positive integer required")
    minimum = tool_output_charge(json.dumps(TOOL_OUTPUT_REFUSAL, ensure_ascii=False))
    if value < minimum:
        raise ValueError("tool output limit cannot fit the complete refusal; minimum=" + str(minimum))
    return value


def bound_tool_output(text: str, limit: int | None) -> str:
    """Return the tool text if it fits, otherwise return the complete refusal response."""
    if limit is None or tool_output_charge(text) <= limit:
        return text
    return json.dumps(TOOL_OUTPUT_REFUSAL, ensure_ascii=False)


def _absolute_runtime_path(value: str | Path) -> str:
    value = str(value)
    if not value or any(ord(c) < 32 for c in value) or not (PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()):
        raise ValueError("hook paths must be absolute in the Era runtime")
    return value


def _windows_command(argv: Iterable[str], env: Mapping[str, str]) -> str:
    # A fixed outer command; literal single quotes inside PowerShell prevent
    # interpolation of paths. EncodedCommand is quoting, not secret storage.
    quote = lambda value: "'" + value.replace("'", "''") + "'"
    assignments = ["[Environment]::SetEnvironmentVariable(" + quote(k) + "," + quote(v) + ",'Process')" for k, v in env.items()]
    script = "\n".join(assignments + ["& " + " ".join(quote(x) for x in argv), "exit $LASTEXITCODE"])
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return "powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand " + encoded


def hook_configuration(server: dict, *, binding: str | Path, path_mapping: str | Path | None = None) -> dict:
    """Build owner-bound hook commands for the validated Era terminal launcher."""
    args = server["args"]
    if len(args) < 5 or args[-5:-1] != ["-m", "era.hosts.terminal_cli", "serve", "--config"]:
        raise ValueError("hooks require the generated era.hosts.terminal_cli serve command")
    config = _absolute_runtime_path(args[-1])
    binding = _absolute_runtime_path(binding)
    argv = [server["command"], *args[:-5], "-m", "era.hosts.terminal_codex_hooks", "--config", config, "--binding", binding, "--forward-bound"]
    if path_mapping is not None:
        argv.extend(["--path-mapping", _absolute_runtime_path(path_mapping)])
    if any(any(ord(c) < 32 for c in value) for value in argv):
        raise ValueError("invalid hook command argument")
    env = server.get("env", {})
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) for k in env):
        raise ValueError("invalid hook environment name")
    windows = PureWindowsPath(server["command"]).name.casefold() == "wsl.exe" or PureWindowsPath(server["command"]).is_absolute() or os.name == "nt"
    command = _windows_command(argv, env) if windows else shlex.join((["env", *[k + "=" + v for k, v in env.items()]] if env else []) + argv)
    handler = {"type": "command", "command": command}
    if windows:
        handler["commandWindows"] = command
    return {
        "description": "Owner-bound Era events; review and trust these hooks in Codex before use.",
        "hooks": {
            event: [{"hooks": [{**handler, "timeout": 3 if event == "Interrupt" else 30}]}]
            for event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Interrupt")
        },
    }


def create_profile(
    mcp_config: str | Path,
    codex_home: str | Path,
    *,
    forward_bound: bool = False,
    binding: str | Path | None = None,
    path_mapping: str | Path | None = None,
    tool_output_token_limit: int | None = None,
    worker_model: str | None = None,
    worker_reasoning_effort: str | None = None,
) -> dict:
    """Write a Codex profile for the supplied MCP server and record its selected worker settings."""
    from ..models.model_configuration import EFFORTS

    if worker_model is not None and (
        not isinstance(worker_model, str) or not worker_model.strip() or len(worker_model) > 512 or any(ord(c) < 32 for c in worker_model)
    ):
        raise ValueError("invalid_worker_model")
    if worker_reasoning_effort is not None and (worker_model is None or worker_reasoning_effort not in EFFORTS):
        raise ValueError("invalid_worker_reasoning_effort")
    tool_output_token_limit = validate_tool_output_limit(tool_output_token_limit)
    source = Path(mcp_config).resolve()
    destination = Path(codex_home)
    if not destination.is_absolute():
        raise ValueError("--codex-home must be absolute")
    destination = destination.resolve()
    value = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict) or set(value) != {"mcpServers"} or not isinstance(value["mcpServers"], dict) or set(value["mcpServers"]) != {"era"}:
        raise ValueError("expected exactly the era-terminal mcp-config output")
    server = value["mcpServers"]["era"]
    if not isinstance(server, dict) or set(server) - {"command", "args", "env"}:
        raise ValueError("unsupported MCP configuration fields")
    if not isinstance(server.get("command"), str) or not server["command"]:
        raise ValueError("missing command")
    if not isinstance(server.get("args"), list) or any(not isinstance(x, str) for x in server["args"]):
        raise ValueError("args must be strings")
    env = server.get("env", {})
    if not isinstance(env, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in env.items()):
        raise ValueError("env must contain strings")
    env = dict(env)
    bound = str(tool_output_token_limit)
    if TOOL_OUTPUT_LIMIT_ENV in env and env[TOOL_OUTPUT_LIMIT_ENV] != bound:
        raise ValueError("conflicting owner tool output limit")
    env[TOOL_OUTPUT_LIMIT_ENV] = bound
    server = {**server, "args": list(server["args"]), "env": env}
    # Windows environment variables do not cross WSL by default. Bind the
    # exact same owner value in the already generated Linux env command.
    if PureWindowsPath(server["command"]).name.casefold() == "wsl.exe":
        args = server["args"]
        if "--" not in args or args[args.index("--") + 1 : args.index("--") + 2] != ["env"]:
            raise ValueError("WSL profile requires the generated explicit env command")
        if any(arg.startswith(TOOL_OUTPUT_LIMIT_ENV + "=") for arg in args):
            raise ValueError("duplicate WSL tool output limit")
        args.insert(args.index("--") + 2, TOOL_OUTPUT_LIMIT_ENV + "=" + bound)
    if forward_bound != (binding is not None) or (path_mapping is not None and not forward_bound):
        raise ValueError("--forward-bound and --binding must be supplied together")
    hooks = hook_configuration(server, binding=binding, path_mapping=path_mapping) if binding is not None else None
    lines = ["# Isolated owner-selected Era profile. No global Codex settings were changed."]
    if worker_model:
        lines.append("model = " + json.dumps(worker_model, ensure_ascii=False))
    if worker_reasoning_effort:
        lines.append("model_reasoning_effort = " + json.dumps(worker_reasoning_effort, ensure_ascii=False))
    lines += [
        "[analytics]",
        "enabled = false",
        "",
        "[mcp_servers.era]",
        "command = " + json.dumps(server["command"], ensure_ascii=False),
        "args = " + json.dumps(server["args"], ensure_ascii=False),
        "startup_timeout_sec = 35",
        "enabled = true",
    ]
    if env:
        lines.extend(["", "[mcp_servers.era.env]"])
        lines.extend(json.dumps(k, ensure_ascii=False) + " = " + json.dumps(v, ensure_ascii=False) for k, v in env.items())
    lines.extend(["", "[mcp_servers.era.tools.era_session]", "output_token_limit = " + str(tool_output_token_limit)])
    configuration = ("\n".join(lines) + "\n").replace(chr(127), r"\u007f")
    tomllib.loads(configuration)
    configuration.encode("utf-8")
    destination.mkdir(parents=True, exist_ok=False)
    with (destination / "config.toml").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(configuration)
    if hooks is not None:
        with (destination / "hooks.json").open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(hooks, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    return {
        "status": "profile_created_not_started",
        "codex_home": str(destination),
        "source": str(source),
        "global_config_modified": False,
        "tool_output_token_limit": tool_output_token_limit,
        "worker_model": worker_model,
        "worker_reasoning_effort": worker_reasoning_effort,
        "active_codex_model_changed": False,
        "activation": "next_client_start",
        "hooks_created": hooks is not None,
        "hook_trust": "owner_review_required" if hooks else "not_configured",
    }
