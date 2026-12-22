"""RPC process setup and malformed server requests."""

import json
import time
from io import BytesIO
from unittest.mock import Mock

import pytest

from era.hosts.chat_rpc import ChatError, _RPC
from era.models.codex_rpc import _CodexRPC
from era.models.transport_common import ModelTransportError


@pytest.mark.parametrize("missing", ["stdin", "stdout", "stderr"])
def test_chat_requires_all_pipes(missing):
    process = Mock()
    setattr(process, missing, None)
    with pytest.raises(ChatError, match="codex_process_pipes_required"):
        _RPC(process, Mock())


@pytest.mark.parametrize("missing", ["stdin", "stdout"])
def test_model_requires_request_and_response_pipes(missing):
    process = Mock()
    setattr(process, missing, None)
    with pytest.raises(ModelTransportError, match="codex_process_pipes_required"):
        _CodexRPC(process, 1024, time.time() + 5, lambda: True)


@pytest.mark.parametrize(("method", "params", "code"), [(12, {}, -32600), ("example", [], -32602), ("example", None, -32602)])
def test_invalid_request_does_not_interrupt_next_event(method, params, code):
    request = json.dumps({"id": 3, "method": method, "params": params}).encode()
    process = Mock(stdin=BytesIO(), stdout=BytesIO(request + b'\n{"method":"ready"}\n'), stderr=BytesIO(), returncode=0)
    handler = Mock()
    client = _RPC(process, handler)
    try:
        assert client.next(time.monotonic() + 5) == {"method": "ready"}
        handler.assert_not_called()
        response = json.loads(process.stdin.getvalue())
        assert response["id"] == 3
        assert response["error"]["code"] == code
    finally:
        client.close()
