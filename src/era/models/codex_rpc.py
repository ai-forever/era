"""Codex app-server JSON-RPC client and its isolation checks."""

from __future__ import annotations
from collections.abc import Callable

import json
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
import tomllib

from ..foundation.process_io import stop_child, write_frame


from collections.abc import Collection


from .transport_common import ModelTransportError, _active, _json


# Verified feature names in Codex 0.167 app-server. Unknown versions must reject
# unsupported strict config; no attempt is made to fall back to broader tools.
_CODEX_DISABLED = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "remote_plugin",
    "hooks",
    "memories",
    "multi_agent",
    "multi_agent_v2",
    "computer_use",
    "browser_use",
    "in_app_browser",
    "image_generation",
    "view_image",
    "code_mode",
    "code_mode_host",
    "skill_search",
    "skill_mcp_dependency_install",
    "workspace_dependencies",
    "request_permissions_tool",
    "goals",
    "sleep_tool",
)


def _codex_mcp_names(home: Path) -> list[str]:
    """Read configuration names only; never inspect authentication material."""
    path = home / "config.toml"
    if not path.exists():
        return []
    try:
        if path.stat().st_size > 2_000_000:
            raise ValueError("configuration_too_large")
        config = tomllib.loads(path.read_text(encoding="utf-8"))
        servers = config.get("mcp_servers", {})
        if not isinstance(servers, dict) or any(
            not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name) or not isinstance(value, dict) for name, value in servers.items()
        ):
            raise ValueError("unsupported_server_name")
        return sorted(servers)
    except (OSError, ValueError, TypeError):
        raise ModelTransportError("codex_existing_configuration_unreadable_or_unsupported") from None


def _codex_check_isolation(value: object) -> set[str]:
    config = value.get("config") if isinstance(value, dict) else None
    if not isinstance(config, dict):
        raise ModelTransportError("codex_effective_isolation_not_confirmed")
    expected = {
        "approval_policy": "never",
        "sandbox_mode": "read-only",
        "web_search": "disabled",
        "model_provider": "openai",
        "service_tier": "default",
        "notify": [],
    }
    features = config.get("features", {})
    if (
        any(config.get(key) != wanted for key, wanted in expected.items())
        or not isinstance(features, dict)
        or features.get("skip_host_skill_discovery") is not True
        or any(features.get(name) is not False for name in _CODEX_DISABLED)
    ):
        raise ModelTransportError("codex_effective_isolation_not_confirmed")
    servers = config.get("mcp_servers", {})
    if not isinstance(servers, dict) or any(not isinstance(server, dict) or server.get("enabled") is not False for server in servers.values()):
        raise ModelTransportError("codex_effective_mcp_not_disabled")
    return set(servers)


def _codex_check_mcp_disabled(status: object, disabled_names: Collection[str]) -> None:
    if not isinstance(status, dict) or status.get("nextCursor"):
        raise ModelTransportError("codex_fa_mcp_configuration_not_empty")
    rows = status.get("data")
    if not isinstance(rows, list):
        raise ModelTransportError("codex_fa_mcp_configuration_not_empty")
    seen = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("name") not in disabled_names
            or row["name"] in seen
            or row.get("runtimeStatus") != "disabled"
            or row.get("tools") != {}
            or row.get("resources") != []
            or row.get("resourceTemplates") != []
        ):
            raise ModelTransportError("codex_fa_mcp_configuration_not_empty")
        seen.add(row["name"])


class _CodexRPC:
    def __init__(
        self,
        process: subprocess.Popen[bytes],
        maximum: int,
        deadline: float,
        is_active: Callable[[], bool],
    ) -> None:
        if process.stdin is None or process.stdout is None:
            raise ModelTransportError("codex_process_pipes_required")
        self._stdout = process.stdout
        self.process, self.maximum = process, maximum
        self.deadline, self.is_active = deadline, is_active
        self.events: queue.Queue[object] = queue.Queue(maxsize=512)
        self.pending: list[dict] = []
        self.number = 0
        self.byte_lock, self.read_bytes = threading.Lock(), 0
        self.closed = threading.Event()
        self.thread_ids: set[str] = set()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        try:
            while True:
                raw = self._stdout.readline(self.maximum + 1)
                if not raw:
                    self._emit(None)
                    return
                with self.byte_lock:
                    self.read_bytes += len(raw)
                    total = self.read_bytes
                if len(raw) > self.maximum or total > self.maximum:
                    self._emit(ModelTransportError("codex_event_too_large"))
                    return
                try:
                    from .transport_common import unique_object

                    value = json.loads(raw, object_pairs_hook=unique_object)
                except (ValueError, UnicodeError):
                    self._emit(ModelTransportError("codex_invalid_event"))
                    return
                if not self._emit(value):
                    return
        except (OSError, ValueError):
            self._emit(None)

    def _emit(self, value: object) -> bool:
        while not self.closed.is_set():
            try:
                self.events.put(value, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def begin_next_operation(self, deadline: float, is_active: Callable[[], bool]) -> None:
        # thread/unsubscribe has acknowledged the previous turn. Remaining
        # asynchronous notifications still have to match the new thread ID.
        """Install the next deadline and cancellation probe and reset the buffered byte count."""
        self.deadline, self.is_active = deadline, is_active
        with self.byte_lock:
            self.read_bytes = 0

    def _check_active(self) -> None:
        if self.closed.is_set():
            raise ModelTransportError("codex_process_ended")
        _active(self.deadline, self.is_active)

    def send(self, value: dict) -> None:
        """Write and flush one newline-delimited JSON message to the child process."""
        raw = (_json(value) + "\n").encode("utf-8")
        if value.get("method") == "turn/interrupt":
            # Best-effort cancellation has its own short grace period.
            deadline = time.monotonic() + 0.5

            def check_interrupt() -> None:
                if time.monotonic() >= deadline:
                    raise TimeoutError("codex_interrupt_timeout")

            write_frame(self.process, raw, check_interrupt)
        else:
            write_frame(self.process, raw, self._check_active)

    def next(self) -> dict:
        """Read the next RPC event, checking the operation deadline while the queue is empty."""
        while True:
            self._check_active()
            try:
                value = self.events.get(timeout=min(0.1, max(0.001, self.deadline - time.time())))
            except queue.Empty:
                continue
            self._check_active()
            if value is None:
                raise ModelTransportError("codex_process_ended")
            if isinstance(value, Exception):
                raise value
            if not isinstance(value, dict):
                raise ModelTransportError("codex_invalid_event")
            if "method" in value and "id" in value:
                # Never authorize tools, permissions, auth forwarding or elicitation.
                self.send({"id": value["id"], "error": {"code": -32601, "message": "Not supported by Era FA transport"}})
                raise ModelTransportError("codex_unexpected_server_request")
            return value

    def send_request(self, method: str, params: dict) -> int:
        """Send a request with the next unique ID without waiting for its response."""
        self.number += 1
        self.send({"id": self.number, "method": method, "params": params})
        return self.number

    def request(self, method: str, params: dict) -> dict:
        """Match a response to this request ID and retain interleaved notifications."""
        number = self.send_request(method, params)
        while True:
            value = self.next()
            if value.get("id") == number:
                if "error" in value:
                    raise ModelTransportError("codex_rpc_rejected", private_evidence={"kind": "rpc_error", "method": method, "error": value["error"]})
                if not isinstance(value.get("result"), dict):
                    raise ModelTransportError("codex_invalid_result")
                return value["result"]
            self.pending.append(value)
            if len(self.pending) > 512:
                raise ModelTransportError("codex_event_buffer_exceeded")


class _CodexServer:
    def __init__(
        self,
        process: subprocess.Popen[bytes],
        rpc: _CodexRPC,
        directory: tempfile.TemporaryDirectory[str],
    ) -> None:
        self.process, self.rpc, self.directory = process, rpc, directory

    def close(self) -> None:
        """Close the child process and release its operation directory."""
        process, rpc = self.process, self.rpc
        rpc.closed.set()
        try:
            stop_child(process, grace=2, readers=(rpc.reader,))
        finally:
            self.directory.cleanup()
