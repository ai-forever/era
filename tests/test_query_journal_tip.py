"""Query events keep the journal readable: its recorded tip always names the last event."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time

import pytest

from era.hosts.query_backends import JournalOnlyBackend
from era.hosts.query_service import QueryService
from . import test_postgres_storage

cluster = test_postgres_storage.cluster


def _service(root: Path) -> QueryService:
    return QueryService(root, "desk", JournalOnlyBackend())


def _activate(service: QueryService, root: Path) -> None:
    service.activate("session", "project", root, "client", "build", [], learning=False)


def test_status_and_restart_work_after_query_events(cluster, tmp_path: Path) -> None:
    deadline = time.time() + 60
    service = _service(tmp_path)
    try:
        _activate(service, tmp_path)
        service.open_task_v2("session", "first", "Which release is current?", deadline)
        assert service.status("session")["journal"]["status"] == "verified"
        receipt = service.close_query_task_v2("session", "first", "closed", "success")["receipt"]
        assert service.verify_journal()["last_chain"] == receipt["sha256"]
    finally:
        service.close()

    # Opening the journal verifies it, so a stale tip used to stop every later start.
    service = _service(tmp_path)
    try:
        assert service.close_query_task_v2("session", "first", "closed", "success")["receipt"] == {**receipt, "replayed": True}
        service.open_task_v2("session", "second", "Which release is next?", deadline)
        assert service.status("session")["journal"]["status"] == "verified"
    finally:
        service.close()


def test_rolled_back_query_event_leaves_the_tip_unchanged(cluster, tmp_path: Path) -> None:
    service = _service(tmp_path)
    try:
        _activate(service, tmp_path)
        before = service.verify_journal()
        with pytest.raises(RuntimeError, match="stop"):
            with service._query_transaction():
                service._qevent("event", "session", "task", "query_context_expired", {})
                raise RuntimeError("stop")
        assert service.verify_journal() == before
    finally:
        service.close()


def test_two_connections_extend_one_chain(cluster, tmp_path: Path) -> None:
    deadline = time.time() + 60
    services = [_service(tmp_path) for _ in range(2)]
    ready = threading.Barrier(2)

    def open_tasks(index: int) -> None:
        for n in range(10):
            ready.wait(20)
            services[index].open_task_v2("session", f"task-{index}-{n}", "Which release is current?", deadline)

    try:
        _activate(services[0], tmp_path)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for result in [pool.submit(open_tasks, i) for i in range(2)]:
                result.result(timeout=40)
        for service in services:
            assert service.verify_journal()["status"] == "verified"
    finally:
        for service in services:
            service.close()
