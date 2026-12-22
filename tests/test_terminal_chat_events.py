"""Regression tests for worker replies and interrupted chat turns."""

from collections import deque
from unittest.mock import Mock

import pytest

from era.hosts.terminal_chat import ChatError, ManagedCodexChat


@pytest.fixture
def chat():
    session = ManagedCodexChat.__new__(ManagedCodexChat)
    session.closed = session.active = session.interruption_unresolved = False
    session.thread_id = "thread"
    session.config = {"model_backend": "codex", "role_models": {"worker": {"model": "local"}}}
    session.host = session.notice = None
    session.event_callback = Mock()
    session.output = Mock()
    session.rpc = Mock()
    session.rpc.request.return_value = {"turn": {"id": "turn"}}
    session.rpc.buffer = deque()
    session.rpc.next.side_effect = ChatError("no_more_events")
    return session


def completion(turn_id="turn"):
    return {"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": turn_id, "status": "completed"}}}


@pytest.mark.parametrize(
    "event",
    [
        {"method": "item/completed", "params": None},
        {"method": "item/completed", "params": {"turnId": "turn", "item": []}},
        {"method": "item/agentMessage/delta", "params": {"turnId": "turn", "itemId": [], "delta": "text"}},
        {"method": "turn/completed", "params": {"turn": None}},
    ],
)
def test_malformed_event_interrupts_without_forwarding(chat, event):
    chat.rpc.buffer.extend([event, completion("other")])
    with pytest.raises(ChatError, match="invalid_codex_notification"):
        chat.turn("hello")
    assert not chat.active and chat.interruption_unresolved
    chat.event_callback.assert_not_called()
    chat.output.assert_not_called()


def test_streamed_prefix_is_not_repeated(chat):
    chat.rpc.buffer.extend(
        [
            {"method": "item/agentMessage/delta", "params": {"turnId": "turn", "itemId": "a", "delta": "Hi"}},
            {"method": "item/completed", "params": {"turnId": "turn", "item": {"id": "a", "type": "agentMessage", "text": "Hi!"}}},
            completion("other"),
            completion(),
        ]
    )
    assert chat.turn("hello")["messages"] == ["Hi!"]
    assert [c.args[0] for c in chat.output.call_args_list] == ["Hi", "!"]
    assert not chat.active and not chat.interruption_unresolved
