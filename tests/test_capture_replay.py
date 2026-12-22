"""Capture replay and validation of imported practice evidence."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from era.experience import memory_publication
from era.hosts import terminal_codex_hooks as hooks
from era.hosts.query_practice import QueryPracticeBridge


@pytest.mark.parametrize("field", ["hook_event_name", "source"])
def test_invalid_event_field_is_a_capture_error(field):
    event = dict(hook_event_name="SessionStart", session_id="s", cwd=str(__file__), source="startup")
    event[field] = []
    with pytest.raises(hooks.CaptureError):
        hooks._parse(json.dumps(event).encode())


def test_duplicate_requires_original_signed_capture(tmp_path, monkeypatch):
    key = tmp_path / "key"
    key.write_bytes(bytes(32))
    owner = dict(session_id="s", project_id="p", project_path=str(tmp_path), client="codex", build="test")
    config = dict(host_binding=owner, namespace="test", host_key_path=str(key))
    monkeypatch.setattr(hooks, "load_config", lambda path: config)
    queue = Mock()
    monkeypatch.setattr(hooks, "_queue", lambda config: queue)
    cursor = queue.execute.return_value
    cursor.fetchall.return_value = []
    cursor.fetchone.side_effect = [None, (0, 0)]
    event = dict(hook_event_name="SessionStart", session_id="s", cwd=str(tmp_path), source="startup")
    raw = json.dumps(event).encode()
    first = hooks.capture("profile", raw)
    assert first["capture"] == "new"
    stored = next(args[1][3] for args, _ in queue.execute.call_args_list if args[0].startswith("INSERT INTO captures"))
    record = json.loads(stored)
    previous = (record["body"]["payload_sha256"], first["state"], stored)
    record["body"]["agent_identity_known"] = True
    cursor.fetchone.side_effect = [previous, (*previous[:2], json.dumps(record))]
    assert hooks.capture("profile", raw)["capture"] == "duplicate"
    with pytest.raises(hooks.CaptureError, match="capture_signature_invalid"):
        hooks.capture("profile", raw)
    assert queue.commit.call_count == 2


@pytest.mark.parametrize("name, value", [("source", []), ("review", None), ("catalog", "invalid"), ("source", {"cards": [None]})])
def test_invalid_import_shape_is_rejected(tmp_path, monkeypatch, name, value):
    bridge = QueryPracticeBridge.__new__(QueryPracticeBridge)
    bridge.service = SimpleNamespace(namespace="team")
    bridge.material_import_config = {"namespace": "team"}
    documents = {"source": {"cards": []}, "review": {}, "catalog": {"source": {}, "cards": []}}
    documents[name] = value
    for kind, data in documents.items():
        (tmp_path / f"{kind}.json").write_text(json.dumps(data), encoding="utf8")
    pin = dict(path=str(tmp_path / "catalog.json"), sha256="hash", revision=1)
    monkeypatch.setattr(memory_publication, "current_memory", lambda config: pin)
    monkeypatch.setattr(memory_publication, "_load_import", Mock())
    with pytest.raises(PermissionError, match="query_practice_import_response_mismatch"):
        bridge._reviewed_source_mapping({}, {}, {})
