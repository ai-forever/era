"""Offline inspection of the installed code, dependency pins and the selected installation."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

from ..experience.memory_readiness import inspect_memory, strict_json
from ..foundation.runtime_io import external_path
from .terminal_integrity import dependency_report, installed_package_integrity, package_integrity
from .terminal_models import load_model_settings
from .terminal_profile import CONFIG_SCHEMA, VERSION, load_config, runtime_settings_report


def mcp_import_ready() -> bool:
    """Check the installed MCP server without loading it into the owner process."""
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", "from mcp.server.fastmcp import FastMCP"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def doctor(config_path: str | Path, *, package_root: str | Path | None = None, now: float | None = None) -> dict:
    """Inspect the installed code, dependency pins and selected installation."""
    selected = load_model_settings(config_path)
    if selected["schema"] == "era-standalone-session-v1":
        from .owner_stage import source_hash

        root = external_path(selected["data_root"])
        learning = external_path(selected["learning_root"])
        if learning != root / "learning":
            raise ValueError("standalone_root_binding_mismatch")
        marker = strict_json((learning / "owner-learning.json").read_text("utf-8"))
        from ..storage.schema_readiness import learning_schema_error

        diagnostic = learning_schema_error(learning / "era.db", namespace=selected["namespace"])
        memory_ready = (
            isinstance(marker, dict)
            and marker.get("schema") == "era-owner-learning-root-v1"
            and marker.get("namespace") == selected["namespace"]
            and marker.get("source_sha256") == selected["source_sha256"] == source_hash()
            and external_path(marker["database"]) == learning / "era.db"
            and marker.get("learning") is True
            and marker.get("frozen") is False
            and not diagnostic
        )
        dependencies = dependency_report()
        package = installed_package_integrity()
        ready = memory_ready and dependencies["verified"] and package["status"] == "verified"
        return {
            "status": "OFFLINE_VALIDATED" if ready else "INCOMPLETE",
            "offline": True,
            "product_version": VERSION,
            "namespace": selected["namespace"],
            "memory_mode": selected["memory_mode"],
            "model_backend": selected["model_backend"],
            "learning_root_ready": memory_ready,
            "learning_schema_error": diagnostic,
            "package": package,
            "dependencies": dependencies,
            "model_calls": 0,
        }
    config = load_config(config_path)
    memory = inspect_memory(
        config["memory_path"], config["namespace"], now=now, allow_empty=config["allow_empty_memory"], expected_sha256=config["memory_sha256"]
    )
    if config.get("memory_pointer_path"):
        from ..experience.memory_publication import current_memory

        try:
            current = current_memory(config)
            memory = inspect_memory(current["path"], config["namespace"], now=now, allow_empty=config["allow_empty_memory"], expected_sha256=current["sha256"])
            memory["publication_state"] = current["publication_state"]
        except (OSError, ValueError, KeyError, TypeError):
            memory = {"state": "invalid", "ready": False, "reason": "current_memory_pointer_invalid"}
    dependencies = dependency_report()
    key = Path(config["host_key_path"])
    key_valid = key.is_file() and key.stat().st_size == 32
    interpreter_valid = Path(config["runtime_python"]).is_file()
    model = runtime_settings_report(config)
    factory_present = importlib.util.find_spec("era.hosts.terminal_service") is not None
    package = package_integrity(package_root) if package_root else installed_package_integrity()
    checks_ok = (
        key_valid
        and interpreter_valid
        and memory["ready"]
        and model["configured"]
        and factory_present
        and dependencies["verified"]
        and package["status"] == "verified"
    )
    return {
        "status": "OFFLINE_VALIDATED" if checks_ok else "INCOMPLETE",
        "offline": True,
        "product_version": VERSION,
        "schema": CONFIG_SCHEMA,
        "config": str(Path(config_path).resolve()),
        "profile": config["profile"],
        "namespace": config["namespace"],
        "interpreter_exists": interpreter_valid,
        "host_key_present": key_valid,
        "dependencies": dependencies,
        "memory": memory,
        "live_revocations": bool(config.get("memory_pointer_path")),
        "package": package,
        "model": model,
        "runtime": {"factory_module_present": factory_present, "live_readiness_verified": False},
        "client": {"status": "NOT_QUALIFIED", "manually_bound": bool(config.get("host_binding"))},
        "paid_calls": 0,
        "core_database_opened": False,
        "mutations": False,
    }
