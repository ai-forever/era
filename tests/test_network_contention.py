"""Only overlapping queries queued before validation may share one owner operation."""

from concurrent.futures import Future, ThreadPoolExecutor
import json
import threading
from unittest.mock import Mock

import pytest

from era.hosts import network
from era.hosts.network_owner import NetworkOwner, RequestError


QUERY = dict(action="query", namespace="work", session="s", task="t", budget=320)


def _grant(path, name="principal"):
    grant = dict(namespace="work", client=name, agent="worker", permissions=["read"])
    path.write_text(json.dumps({"clients": {"first": grant, "second": grant}}), encoding="utf-8")


@pytest.fixture
def endpoint(tmp_path):
    with network._Server(("127.0.0.1", 0), network._Handler) as server:
        server.memory = Mock(spec=NetworkOwner)
        server.memory.owner = Mock(memory_mode="bastion", direct=None)
        server.memory.namespace = "work"
        server.memory.grants_path = tmp_path / "grants.json"
        _grant(server.memory.grants_path)
        server.memory.cached_receipt.return_value = None
        server.memory.dispatch.return_value = {"artifacts": ["confirmed"]}
        yield server


def _waiter(monkeypatch):
    waiting = threading.Event()

    class Observed(Future):
        def result(self, *args, **kwargs):
            if not self.done():
                waiting.set()
            return super().result(*args, **kwargs)

    monkeypatch.setattr(network, "Future", Observed)
    return waiting


@pytest.mark.parametrize("fail", [False, True])
def test_one_query_per_queue_group_and_no_retained_result(endpoint, monkeypatch, fail):
    waiting = _waiter(monkeypatch)
    if fail:
        endpoint.memory.dispatch.side_effect = RequestError(409, "borrow_no_longer_valid")
    with ThreadPoolExecutor(max_workers=2) as pool:
        with endpoint.dispatch_lock:
            calls = [pool.submit(endpoint.dispatch, "first", QUERY.copy()) for _ in range(2)]
            assert waiting.wait(3)
            assert not endpoint.memory.dispatch.called
        for call in calls:
            if fail:
                with pytest.raises(RequestError, match="borrow_no_longer_valid"):
                    call.result(timeout=3)
            else:
                assert call.result(timeout=3) == {"artifacts": ["confirmed"]}
    endpoint.memory.dispatch.assert_called_once_with("first", QUERY, expected_reader=("principal", "worker"))
    assert not endpoint._queued
    endpoint.memory.dispatch.side_effect = None
    endpoint.memory.dispatch.return_value = {"artifacts": []}
    assert endpoint.dispatch("first", QUERY) == {"artifacts": []}
    assert endpoint.memory.dispatch.call_count == 2


def test_query_after_start_cannot_reuse_inflight_delivery(endpoint, monkeypatch):
    started, release, joined = threading.Event(), threading.Event(), threading.Event()
    real = endpoint._read

    def observe(key, req):
        if started.is_set():
            joined.set()
        return real(key, req)

    def serve(*args, **kwargs):
        if started.is_set():
            return {"artifacts": []}
        started.set()
        assert release.wait(4)
        return {"artifacts": ["old"]}

    monkeypatch.setattr(endpoint, "_read", observe)
    endpoint.memory.dispatch.side_effect = serve
    with ThreadPoolExecutor(max_workers=2) as pool:
        earlier = pool.submit(endpoint.dispatch, "first", QUERY)
        try:
            assert started.wait(3)
            later = pool.submit(endpoint.dispatch, "first", QUERY)
            assert joined.wait(3)
        finally:
            release.set()
        assert earlier.result(timeout=3) == {"artifacts": ["old"]}
        assert later.result(timeout=3) == {"artifacts": []}


def test_readers_and_budgets_are_isolated(endpoint, monkeypatch):
    gate = threading.Barrier(4, timeout=4)
    real = endpoint._read

    def observe(key, req):
        gate.wait()
        return real(key, req)

    monkeypatch.setattr(endpoint, "_read", observe)
    with ThreadPoolExecutor(max_workers=3) as pool:
        with endpoint.dispatch_lock:
            calls = [pool.submit(endpoint.dispatch, client, dict(QUERY, budget=n)) for client, n in [("first", 320), ("first", 321), ("second", 320)]]
            gate.wait()
        for call in calls:
            call.result(timeout=3)
    assert endpoint.memory.dispatch.call_count == 3


def test_rebinding_rejected_before_start_and_before_release(endpoint):
    acl = endpoint.memory.grants_path
    _grant(acl, "replacement")
    with pytest.raises(RequestError, match="access_denied"):
        NetworkOwner.dispatch(endpoint.memory, "first", QUERY, expected_reader=("principal", "worker"))
    _grant(acl)

    def change_grant(*args, **kwargs):
        _grant(acl, "replacement")
        return {"artifacts": ["old"]}

    endpoint.memory.dispatch.side_effect = change_grant
    with pytest.raises(RequestError, match="access_denied"):
        endpoint.dispatch("first", QUERY)
    assert not endpoint._queued and not endpoint.dispatch_lock.locked()


def test_timeout_does_not_leave_a_pending_read_or_block_receipts(endpoint, monkeypatch):
    monkeypatch.setattr(network, "_OWNER_WAIT_S", 0.01)
    with endpoint.dispatch_lock:
        with pytest.raises(RequestError, match="owner_busy"):
            endpoint.dispatch("first", QUERY)
        assert not endpoint._queued
        endpoint.memory.cached_receipt.return_value = {"state": "completed"}
        assert endpoint.dispatch("first", {"action": "receipt"}) == {"state": "completed"}
    assert not endpoint.memory.dispatch.called
