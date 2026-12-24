"""Validate owner-supplied terminal settings and task boundaries without starting a host."""

from __future__ import annotations

from ..storage.host_journals import ConfigurationJournal
import hashlib
from pathlib import Path
import re

from ..experience.memory_readiness import strict_json
from ..models.model_configuration import normalize_model_configuration
from .. import _version
from ..foundation.runtime_io import external_path, io_path, is_sha256

VERSION = _version.__version__

CONFIG_SCHEMA = "era-terminal-config-v2"
CLOSED_QUERY_TASK_STATES = frozenset({"complete", "interrupted", "expired"})


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def namespace_dir(journal_dir: str | Path, namespace: str) -> Path:
    """Per-namespace directory holding the host key and session journal."""
    return Path(journal_dir) / _sha(namespace.encode())[:24]


def host_key_matches(config: dict) -> bool:
    """Whether the configured host key is the one bound to the namespace."""
    expected = namespace_dir(config["journal_dir"], config["namespace"]) / "host.key"
    return Path(config["host_key_path"]).resolve() == expected.resolve()


def check_query_profile(config: dict) -> Path:
    """Require the query-only profile and core paths under data_root; return the root."""
    if (
        config.get("profile") != "query-only"
        or config.get("learning") is not False
        or config.get("environment_tools") is not False
        or config.get("retrieval") != "fa"
    ):
        raise ValueError("unsupported_terminal_profile")
    root = external_path(config["data_root"])
    for key in ("journal_dir", "runtime_root", "host_key_path"):
        if not external_path(config[key]).is_relative_to(root):
            raise ValueError("configured_path_outside_data_root")
    return root


def load_config(path: str | Path) -> dict:
    """Load and validate a terminal profile."""
    location = external_path(path)
    value = strict_json(io_path(location).read_text("utf-8-sig"))
    if not isinstance(value, dict) or value.get("schema") != CONFIG_SCHEMA:
        raise ValueError("unsupported_terminal_config")
    normalize_model_configuration(value, allow_incomplete=True)
    if any(key in value for key in ("api_key", "token", "password", "provider_key")):
        raise ValueError("credentials_must_not_be_in_config")
    namespace = value.get("namespace")
    if not isinstance(namespace, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", namespace):
        raise ValueError("invalid_terminal_namespace")
    root = check_query_profile(value)
    if not host_key_matches(value):
        raise ValueError("host_key_namespace_mismatch")
    if not location.is_relative_to(root):
        raise ValueError("config_outside_data_root")
    if value.get("memory_path"):
        if not external_path(value["memory_path"]).is_relative_to(root):
            raise ValueError("memory_outside_data_root")
        if not is_sha256(value.get("memory_sha256")):
            raise ValueError("memory_hash_required")
    if value.get("memory_pointer_path"):
        if not external_path(value["memory_pointer_path"]).is_relative_to(root):
            raise ValueError("memory_pointer_outside_data_root")
    if not Path(value["runtime_python"]).is_absolute():
        raise ValueError("absolute_interpreter_required")
    if type(value.get("allow_empty_memory")) is not bool:
        raise ValueError("explicit_empty_memory_setting_required")
    if "host_binding" in value:
        binding = value["host_binding"]
        if not isinstance(binding, dict) or any(
            not isinstance(binding.get(key), str) or not binding[key].strip() for key in ("session_id", "project_id", "project_path", "client", "build")
        ):
            raise ValueError("invalid_host_binding")
    return value


def runtime_settings_report(config: dict) -> dict:
    """Pure config validation shared by startup and offline doctor; no imports of runtime."""
    reasons = []
    try:
        normalize_model_configuration(config)
    except ValueError as exc:
        reasons.append(str(exc))
    return {
        "configured": not reasons,
        "reasons": reasons,
        "availability_checked": False,
        "model_backend": config.get("model_backend"),
        "credentials_checked": False,
    }


def assert_configuration_idle(config: dict) -> None:
    """Read-only task boundary; a new config must not replace an active model."""
    from ..storage import pg_namespace
    from ..storage.host_journals import configuration_journal

    journal = namespace_dir(config["journal_dir"], config["namespace"]) / "session-journal"
    if not pg_namespace.schema_exists("host_session", str(journal.resolve())):
        return
    with configuration_journal(journal) as snapshot:
        assert_journal_idle(snapshot)


def assert_journal_idle(snapshot: ConfigurationJournal) -> None:
    """Consistent cross-session guard for offline and live owner changes."""
    for body in snapshot.query_tasks():
        record = strict_json(body)
        if not isinstance(record, dict):
            raise ValueError("configuration_journal_unreadable")
        if record.get("state") not in CLOSED_QUERY_TASK_STATES:
            raise ValueError("model_change_requires_closed_tasks")
    if snapshot.has_blocking_stage() or snapshot.has_reserved_report():
        raise ValueError("model_change_requires_resolved_operations")
    closed_states = ("complete", "completed", "published", "interrupted", "expired", "failed", "publication_held", "control_complete")
    if snapshot.has_other_task_state(closed_states):
        raise ValueError("model_change_requires_closed_tasks")
    if snapshot.has_pending_query():
        raise ValueError("model_change_requires_resolved_operations")
    for body in snapshot.terminal_dispatches():
        record = strict_json(body)
        if not isinstance(record, dict):
            raise ValueError("configuration_journal_unreadable")
        if record.get("state") in {"admitted", "unknown"}:
            raise ValueError("model_change_requires_finished_model_calls")
