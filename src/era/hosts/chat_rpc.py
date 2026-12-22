"""JSON-RPC client for the managed Codex app-server process."""

from __future__ import annotations

from collections.abc import Callable

from collections import deque
import json
import queue
import subprocess
import threading
import time

from ..foundation.process_io import stop_child, write_frame


MAX_FRAME = 4 * 1024 * 1024


class ChatError(RuntimeError):
    pass


class _TurnStartRejected(ChatError):
    """The host explicitly declined to create this turn."""


class _RPC:
    """One owned JSONL process; unknown server requests are never auto-approved."""

    def __init__(self, process: subprocess.Popen[bytes], server_request: Callable[[str, dict[str, object]], dict[str, object]]) -> None:
        if process.stdin is None or process.stdout is None or process.stderr is None:
            raise ChatError("codex_process_pipes_required")
        self._stdout = process.stdout
        self._stderr = process.stderr
        self.process, self.server_request = process, server_request
        self.queue: queue.Queue[dict[str, object] | ChatError] = queue.Queue(maxsize=512)
        self.buffer: deque[dict[str, object]] = deque()
        self.number = 0
        self.closed = threading.Event()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.stderr_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        try:
            self.reader.start()
            self.stderr_reader.start()
        except BaseException:
            self.closed.set()
            stop_child(process, grace=0, readers=(self.reader, self.stderr_reader))
            raise

    def _enqueue(self, value: dict[str, object] | ChatError) -> None:
        while not self.closed.is_set():
            try:
                self.queue.put(value, timeout=0.1)
                return
            except queue.Full:
                pass

    def _read(self) -> None:
        try:
            while not self.closed.is_set():
                raw = self._stdout.readline(MAX_FRAME + 1)
                if not raw:
                    self._enqueue(ChatError("codex_process_ended"))
                    return
                if len(raw) > MAX_FRAME:
                    self._enqueue(ChatError("codex_frame_too_large"))
                    return
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError()
                self._enqueue(value)
        except (OSError, ValueError, UnicodeError):
            self._enqueue(ChatError("codex_invalid_event"))

    def _drain_stderr(self) -> None:
        # Do not print raw diagnostics which could contain private account data.
        try:
            while not self.closed.is_set() and self._stderr.read(4096):
                pass
        except (OSError, ValueError):
            pass

    def send(self, value: dict[str, object], deadline: float) -> None:
        raw = (json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(raw) > MAX_FRAME:
            raise ChatError("codex_request_too_large")

        def check() -> None:
            if self.closed.is_set():
                raise ChatError("codex_pipe_closed")
            if time.monotonic() >= deadline:
                raise ChatError("codex_host_deadline_exceeded")

        try:
            write_frame(self.process, raw, check)
        except (OSError, ValueError):
            raise ChatError("codex_pipe_closed") from None

    def next(self, deadline: float) -> dict[str, object]:
        while time.monotonic() < deadline:
            if self.closed.is_set():
                raise ChatError("codex_pipe_closed")
            try:
                value = self.queue.get(timeout=min(0.1, max(0.001, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if self.closed.is_set():
                raise ChatError("codex_pipe_closed")
            if time.monotonic() >= deadline:
                raise ChatError("codex_host_deadline_exceeded")
            if isinstance(value, Exception):
                raise value
            if "method" in value and "id" in value:
                method, params = value["method"], value.get("params", {})
                if not isinstance(method, str):
                    self.send({"id": value["id"], "error": {"code": -32600, "message": "Invalid request"}}, deadline)
                    continue
                if not isinstance(params, dict):
                    self.send({"id": value["id"], "error": {"code": -32602, "message": "Invalid params"}}, deadline)
                    continue
                try:
                    result = self.server_request(method, params)
                    self.send({"id": value["id"], "result": result}, deadline)
                except (ChatError, ValueError, PermissionError):
                    self.send({"id": value["id"], "error": {"code": -32601, "message": "Request not supported or not authorized by this host"}}, deadline)
                continue
            return value
        raise ChatError("codex_host_deadline_exceeded")

    def request(self, method: str, params: dict[str, object], deadline: float) -> dict[str, object]:
        self.number += 1
        identity = self.number
        self.send({"id": identity, "method": method, "params": params}, deadline)
        while True:
            value = self.next(deadline)
            if value.get("id") == identity:
                error = value.get("error")
                if method == "turn/start" and isinstance(error, dict) and error.get("code") in (-32601, -32602):
                    raise _TurnStartRejected("codex_request_rejected:turn_start")
                result = value.get("result")
                if "error" in value or not isinstance(result, dict):
                    raise ChatError("codex_request_rejected:" + method.replace("/", "_"))
                return result
            self.buffer.append(value)
            if len(self.buffer) > 512:
                raise ChatError("codex_event_buffer_exceeded")

    def close(self) -> dict[str, object]:
        self.closed.set()
        forced = stop_child(self.process, grace=5, readers=(self.reader, self.stderr_reader))
        return {"native_exit_code": self.process.returncode, "native_outer_wait": True, "native_forced_exit": forced}
