"""Terminal service failures must not be treated as successful deliveries."""

from unittest.mock import Mock

import pytest

from era.hosts import task_scoped_fa, terminal_service
from era.hosts.terminal_host import StandaloneTerminalHost


@pytest.mark.parametrize("result", [None, [], {}, {"query_id": None}, {"query_id": ""}])
def test_invalid_result_cannot_be_delivered(result):
    service = Mock()
    service.session_binding.return_value = {"project_id": "p"}
    service.query_backend.read_only_expired = False
    action = Mock(profile="query-only")
    action.invoke.return_value = result
    with pytest.raises(ValueError, match="invalid_host_response"):
        terminal_service.dispatch(service, "query_v2", {"session_id": "s", "task_key": "t"}, {"session": "s", "project": "p"}, actions={"query_v2": action})
    service.validate_current_response.assert_not_called()


def test_unbound_selector_does_not_create_model_client(tmp_path, monkeypatch):
    monkeypatch.setattr(task_scoped_fa, "current_memory", lambda config: {"path": tmp_path / "catalog.json"})
    factory = Mock()
    selector = task_scoped_fa.TaskScopedFA({"namespace": "team"}, factory)
    with pytest.raises(PermissionError, match="query_operation_not_owned"):
        selector.select(question="example")
    with pytest.raises(RuntimeError, match="query_service_not_bound"):
        selector.select(question="example", selection_context={"operation_id": "operation"})
    factory.assert_not_called()


def test_invalid_command_event_is_not_recorded():
    host = StandaloneTerminalHost.__new__(StandaloneTerminalHost)
    host.turn = {"id": "turn"}
    host.session_id = "session"
    assert host._capture_active_event({"turnId": "turn", "threadId": "session", "item": []}) is None
