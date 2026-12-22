"""Install the verified wheelhouse and provision a fresh owner root on Windows, macOS or Linux."""

import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

from .version import WHEEL


class InstallError(Exception):
    """An installation failure whose message is safe to display."""


def run_step(stage, command, env, json_mode):
    # Never print CalledProcessError, the child command or raw failure output.
    # All three can include proxy credentials or database connection details.
    try:
        result = subprocess.run(command, env=env, check=True, capture_output=True)
    except (subprocess.CalledProcessError, OSError):
        hint = {
            "venv": "Check Python 3.12, ensurepip and write access.",
            "pip": "Check the offline kit and available disk space.",
            "setup": "Check PostgreSQL connectivity, schema permissions and model options.",
        }[stage]
        raise InstallError(f"{stage} failed. {hint}") from None
    if not json_mode and result.stdout:
        print(result.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n"), end="", flush=True)


def new_external(value, bundle):
    raw = Path(value).expanduser()
    if not raw.is_absolute():
        raise ValueError("absolute_destination_required")
    # Darwin's native temp locations can start with the standard /var or /tmp
    # symlink. Canonicalize only the OS alias, then check every remaining parent.
    if sys.platform == "darwin" and len(raw.parts) > 1 and raw.parts[1] in {"tmp", "var"}:
        alias = Path("/") / raw.parts[1]
        canonical = Path("/private") / raw.parts[1]
        if alias.is_symlink() and alias.resolve() == canonical:
            raw = canonical / raw.relative_to(alias)
    result = raw.resolve()
    if result.exists() or result.is_relative_to(bundle):
        raise ValueError("destination_must_be_new_and_outside_bundle")
    if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()) for p in (raw, *raw.parents)):
        raise ValueError("destination_has_link_parent")
    return result


def venv_python(venv):
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def child_environment(temporary):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIP_") and k.upper() not in {"PYTHONHOME", "PYTHONPATH"}}
    env.update(
        PIP_CONFIG_FILE=os.devnull,
        PIP_NO_INDEX="1",
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        PYTHONDONTWRITEBYTECODE="1",
        TEMP=str(temporary),
        TMP=str(temporary),
        TMPDIR=str(temporary),
    )
    return env


def install_fresh(bundle, venv, data, args):
    """Bootstrap with the standard library only. Validate model options in the installed CLI."""
    missing = [k for k in ("ERA_PG_HOST", "ERA_PG_DBNAME", "ERA_PG_PASSWORD", "ERA_PG_USER") if not os.environ.get(k)]
    if missing:
        raise InstallError("era_postgres_configuration_missing:" + ",".join(missing))
    # Exclusively reserve the venv before any operation that might need cleanup.
    venv.mkdir(mode=0o700, parents=True, exist_ok=False)
    owned = venv.lstat()
    python = venv_python(venv)
    temporary = venv / "tmp"
    try:
        temporary.mkdir(mode=0o700)
        env = child_environment(temporary)
        run_step("venv", [sys.executable, "-I", "-X", "utf8", "-B", "-m", "venv", str(venv)], env, args.json)
        wheel = bundle / "wheels" / WHEEL
        # A universal bundle's dependencies/ holds Windows, macOS and Linux wheels and pip
        # selects this host's tags; a platform bundle holds only one platform's wheels, and
        # the caller's verify(bundle, host=...) already rejected a mismatched host before
        # install_fresh() was ever called, so dependencies/ here always matches this host.
        run_step(
            "pip",
            [
                str(python),
                "-I",
                "-X",
                "utf8",
                "-B",
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-cache-dir",
                "--only-binary=:all:",
                "--find-links",
                str(bundle / "dependencies"),
                str(wheel),
            ],
            env,
            args.json,
        )
        command = [
            str(python),
            "-I",
            "-X",
            "utf8",
            "-B",
            "-m",
            "era.hosts.terminal_cli",
            "setup",
            "--data-root",
            str(data),
            f"--namespace={args.namespace}",
            "--model-backend",
            args.backend,
            "--context-tokens",
            str(args.context_tokens),
            "--max-output-tokens",
            str(args.max_output_tokens),
        ]
        for name in ("fa_model", "worker_model", "verifier_model", "verifier_effort", "base_url", "api_key_env", "proxy_url", "proxy_env"):
            value = getattr(args, name)
            if value is not None:
                command.append("--" + name.replace("_", "-") + "=" + value)
        if args.codex_use_existing_login:
            command.append("--codex-use-existing-login")
        if args.no_proxy:
            command.append("--no-proxy")
        run_step("setup", command, env, args.json)
    except BaseException:
        # A concurrent creator may own the requested memory path. Retain it
        # even when setup failed partway and reserve a fresh path on the retry.
        if data.exists() or data.is_symlink():
            print("The memory path is occupied. Its contents were preserved. Retry with a new --data-root.", file=sys.stderr)
        try:
            current = venv.lstat()
            if stat.S_ISDIR(current.st_mode) and os.path.samestat(current, owned):
                shutil.rmtree(venv)
            else:
                print("The venv path changed during setup and was preserved.", file=sys.stderr)
        except FileNotFoundError:
            pass
        except OSError:
            print("Automatic venv cleanup failed. Retry with a new --venv.", file=sys.stderr)
        raise
    return python
