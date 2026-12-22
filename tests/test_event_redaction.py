"""Event filtering at the storage boundary."""

import json
from contextlib import nullcontext

from era.storage import database as db
from era.experience import operations


def test_event_filters_nested_credentials_without_mutating_input(monkeypatch):
    captured = {}
    monkeypatch.setenv("ERA_LLM_API_KEY", "synthetic-model-value")
    monkeypatch.setenv("ERA_PG_PASSWORD", "synthetic-storage-value")
    monkeypatch.setattr(db, "independent_transaction", nullcontext)
    monkeypatch.setattr(db, "write_telemetry", lambda connection, table, row: captured.update(row))
    detail = {"nested": [{"refreshToken": "private-value", "tokens": 42}], "message": "Bearer synthetic-auth-value synthetic-storage-value"}
    db.log("example", "synthetic-model-value", detail)
    assert captured["ref"] == "[redacted]"
    assert json.loads(captured["detail"])["nested"] == [{"refreshToken": "[redacted]", "tokens": 42}]
    assert detail["nested"][0]["refreshToken"] == "private-value"
    assert "synthetic-" not in captured["detail"]
    assert "synthetic-" not in operations.dumps(detail)


def test_event_filters_url_and_query_credentials():
    text = "postgresql://" + "user:private-value" + "@localhost/db?token=private-value"
    assert operations.safe(text) == "postgresql://[redacted]@localhost/db?token=[redacted]"
