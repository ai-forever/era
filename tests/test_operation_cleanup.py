"""Deadlines and cleanup use local processes only. No provider is contacted."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import Mock

import pytest

from era.hosts.chat_rpc import ChatError, _RPC
from era.models.codex_model_session import CodexProcessSession
from era.models.codex_rpc import _CodexRPC, _CodexServer
from era.models.http_model_session import http_model_session
from era.models.transport_common import ModelTransportError


def _silent_child():
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(15)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def test_chat_deadline_interrupts_full_pipe_and_joins_readers():
    with _silent_child() as child:
        rpc = _RPC(child, Mock())
        try:
            with pytest.raises(ChatError, match="codex_host_deadline_exceeded"):
                rpc.request("example", {"data": "x" * 2_000_000}, time.monotonic() + 0.5)
            child.wait(timeout=3)
        finally:
            rpc.close()
        assert not rpc.reader.is_alive() and not rpc.stderr_reader.is_alive()
        assert all(pipe.closed for pipe in (child.stdin, child.stdout, child.stderr))


def test_model_cancellation_during_write_reaps_server():
    with _silent_child() as child, tempfile.TemporaryDirectory() as root:
        cancel = threading.Event()
        rpc = _CodexRPC(child, 4096, time.time() + 10, lambda: not cancel.is_set())
        server = _CodexServer(child, rpc, tempfile.TemporaryDirectory(dir=root))
        timer = threading.Timer(0.5, cancel.set)
        timer.start()
        try:
            with pytest.raises(ModelTransportError, match="model_operation_cancelled"):
                rpc.request("example", {"data": "x" * 2_000_000})
            child.wait(timeout=3)
        finally:
            timer.cancel()
            timer.join()
            server.close()
        assert not rpc.reader.is_alive()
        assert not any(thread.name == "era-stdio-write" for thread in threading.enumerate())


def test_pool_close_drains_leases_even_if_one_child_fails():
    pool = CodexProcessSession()
    good, bad = Mock(), Mock()
    bad.close.side_effect = OSError("failed to close")
    cleaned = threading.Event()
    good.close.side_effect = cleaned.set
    assert pool.put("first", good) and pool.put("second", bad)
    pool.take("busy")
    with ThreadPoolExecutor(1) as executor:
        closing = executor.submit(pool.close)
        try:
            assert cleaned.wait(timeout=3)
            assert not closing.done()
        finally:
            pool.release()
        with pytest.raises(OSError, match="failed to close"):
            closing.result(timeout=3)
    good.close.assert_called_once()
    bad.close.assert_called_once()


def test_http_close_cancels_active_call_and_releases_portal_once():
    started, finished = threading.Event(), threading.Event()

    async def blocked():
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            finished.set()

    with http_model_session() as session:
        future = session.submit(blocked)
        assert started.wait(timeout=3)
        session.close()
    assert future.done() and finished.is_set()
    assert not session.active
    with pytest.raises(RuntimeError, match="model_http_session_closed"):
        session.submit(blocked)


def test_close_wakes_chat_waiting_for_response():
    with _silent_child() as child, ThreadPoolExecutor(1) as executor:
        rpc = _RPC(child, Mock())
        pending = executor.submit(rpc.next, time.monotonic() + 10)
        child.kill()
        rpc.close()
        with pytest.raises(ChatError, match="codex_pipe_closed|codex_process_ended"):
            pending.result(timeout=2)
