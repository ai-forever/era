"""Only the interrupted MCP branch may lose its active query."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time

import pytest

from era.hosts.query_backends import JournalOnlyBackend
from era.hosts.task_scoped_fa import TaskScopedFA
from era.hosts.terminal_mcp import _MCPQueryCancellation
from era.hosts.terminal_query_service import TerminalQueryService, _MCP_QUERY_CALL
from . import test_postgres_storage
from .test_query_verification import _card, _publish

cluster = test_postgres_storage.cluster


def test_cancel_in_flight_clarification_keeps_peer_active(cluster, tmp_path: Path) -> None:
    inventory = _publish(tmp_path, [_card(1, "Read the package release notes.")])
    payload = json.loads(inventory.read_text("utf8"))
    payload["namespace"] = "desk"
    inventory.write_text(json.dumps(payload), "utf8")
    config = dict(memory_path=str(inventory), namespace="desk", memory_sha256=hashlib.sha256(inventory.read_bytes()).hexdigest(), allow_empty_memory=False)
    started = threading.Event()
    release = threading.Event()
    calls = []
    cancel = _MCPQueryCancellation()

    def factory(config, **kwargs):
        def complete(request, purpose, deadline):
            calls.append(kwargs["operation_id"])
            if getattr(_MCP_QUERY_CALL, "cancellation", None) is cancel:
                started.set()
                assert release.wait(25)
            return dict(action="clarify", questions=[dict(prompt="Which release?", options=["stable", "preview"])])

        return complete

    selector = TaskScopedFA(config, factory)
    service = TerminalQueryService(tmp_path, "desk", JournalOnlyBackend(), query_backend=selector)
    selector.service = service
    question = "Which package is required?"
    deadline = time.time() + 90

    def ask(key):
        if key == "primary":
            _MCP_QUERY_CALL.cancellation = cancel
        try:
            revision = service.context_v2("session", key)["context_revision"]
            return service.query_v2("session", key, "request", question, revision, deadline=deadline)
        finally:
            _MCP_QUERY_CALL.cancellation = None

    try:
        service.activate("session", "project", tmp_path, "client", "build", [], learning=False)
        for key in ["primary", "peer"]:
            service.open_task_v2("session", key, question, deadline)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(ask, "primary")
            try:
                if not started.wait(5):
                    future.result()
                    pytest.fail("the selector did not start")
                cancel.cancelled.set()
                cancel.interrupt_bound()
                assert service.query_task_status_v2("session", "primary")["terminal_outcome"] == "interrupted"
                assert ask("peer")["status"] == "needs_clarification"
            finally:
                release.set()
            with pytest.raises(ValueError):
                future.result(timeout=15)
        assert calls.count(calls[0]) == 1
        assert service.query_task_status_v2("session", "peer")["terminal_outcome"] is None
        row = service.db.execute("SELECT state FROM query_operations_v2 WHERE task_key='primary'").required_row()
        assert row[0] == "failed"
    finally:
        service.close()
