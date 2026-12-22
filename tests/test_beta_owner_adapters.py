"""Incomplete and contradictory model completions must not reach FA publication."""

import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from era.models import codex_model_transport as codex
from era.models.http_model_transport import HTTPModelTransport
from era.models.transport_common import ModelTransportError, complete_text


def _check(adapter, case):
    request = dict(model="local", messages=[dict(role="user", content="A")], max_tokens=10)

    def invoke():
        return adapter.complete(request, deadline=time.time() + 30, is_active=lambda: True)

    if case == "ok":
        assert complete_text(invoke()) == "{}"
    else:
        with pytest.raises(ModelTransportError) as error:
            invoke()
        assert error.value.dispatch_started
        assert error.value.code not in {"codex_transport_failed", "model_transport_failed"}


@pytest.mark.parametrize("backend", ["openrouter", "openai-compatible"])
@pytest.mark.parametrize(
    "case", ["ok", "truncated", "conflicting-native", "foreign-model", "partial", "details", "error", "multiple", "index", "delta", "message"]
)
def test_http_completion(monkeypatch, backend, case):
    message = dict(role="assistant", content="{}")
    choice = dict(message=message, finish_reason="stop", index=0)
    envelope = dict(choices=[choice], model="local")
    if case == "truncated":
        choice.pop("finish_reason")
    elif case == "conflicting-native":
        choice["native_finish_reason"] = "length"
    elif case == "foreign-model":
        envelope["model"] = "other"
    elif case == "partial":
        envelope["status"] = "incomplete"
    elif case == "details":
        envelope["incomplete_details"] = {"reason": "max_output_tokens"}
    elif case == "error":
        envelope["error"] = {"message": "cancelled"}
    elif case == "multiple":
        envelope["choices"].append(choice)
    elif case == "index":
        choice["index"] = 1
    elif case == "delta":
        choice["delta"] = dict(content="uncommitted")
    elif case == "message":
        message["status"] = "failed"
    options = dict(api_key_env="ERA_TEST_KEY")
    if backend != "openrouter":
        options["base_url"] = "https://example.invalid/v1"
    monkeypatch.setenv("ERA_TEST_KEY", "fixture")
    client = httpx.AsyncClient
    mock = httpx.MockTransport(lambda request: httpx.Response(200, json=envelope))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=mock, **kw))
    _check(HTTPModelTransport(dict(model_backend=backend, provider_config=options)), case)


@pytest.mark.parametrize(
    "case", ["ok", "foreign-turn", "foreign-thread", "turn-error", "two-finals", "no-final", "partial", "error", "different-final", "different-id"]
)
def test_codex_completion(monkeypatch, tmp_path, case):
    item = dict(type="agentMessage", id="final", phase="final_answer", text="{}")
    params = dict(threadId="thread", turnId="turn", item=item)
    turn = dict(id="turn", status="completed", items=[item.copy()])
    finished = dict(method="item/completed", params=params)
    pending = [finished, dict(method="turn/completed", params=dict(threadId="thread", turn=turn))]
    if case == "foreign-turn":
        params["turnId"] = "other"
    elif case == "foreign-thread":
        params["threadId"] = "other"
    elif case == "turn-error":
        turn["error"] = {"message": "cancelled"}
    elif case == "two-finals":
        pending.insert(0, finished)
    elif case == "no-final":
        pending.pop(0)
    elif case == "partial":
        item["status"] = "incomplete"
    elif case == "error":
        params["error"] = {"message": "failed"}
    elif case == "different-final":
        turn["items"][0]["text"] = "other"
    elif case == "different-id":
        turn["items"][0]["id"] = "other"
    responses = {
        "initialize": {},
        "mcpServerStatus/list": {"data": []},
        "thread/start": dict(model="local", reasoningEffort="medium", thread=dict(id="thread")),
        "turn/start": dict(turn=dict(id="turn")),
    }
    rpc = SimpleNamespace(thread_ids=set(), pending=pending, request=lambda name, _: responses[name], send=lambda _: None, send_request=lambda *_: None)
    monkeypatch.setattr(codex, "find_model_executable", lambda _: sys.executable)
    monkeypatch.setattr(codex, "_CodexServer", lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(codex, "_CodexRPC", lambda *_: rpc)
    monkeypatch.setattr(codex.subprocess, "Popen", lambda *a, **kw: object())
    options = dict(codex_home=str(tmp_path), reasoning_effort="medium")
    _check(codex.CodexModelTransport(dict(provider_config=options)), case)
