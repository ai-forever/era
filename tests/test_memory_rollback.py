"""A rollback needs a matching completed publication, including after recovery."""

import pytest

from era.experience import memory_publication as publication


@pytest.fixture
def history(tmp_path, monkeypatch):
    config = {"data_root": str(tmp_path), "namespace": "test", "memory_sha256": "initial"}

    def load(config, path, sha, revision=None):
        return {"state": "ready", "path": path, "sha256": sha, "revision": sha}, {}, {}

    monkeypatch.setattr(publication, "_load_import", load)

    def publish(name, previous, operation, rollback=False):
        target = dict(config, memory_path=str(tmp_path / name), memory_sha256=name)
        return publication.publish_memory(config, target, expected_previous_sha256=previous, operation_id=operation, rollback=rollback)

    publish("first", "initial", "a")
    publish("second", "first", "b")
    return config, publish


def test_rollback_to_completed_publication(history):
    config, publish = history
    publish("first", "second", "c", rollback=True)
    pointer, state = publication._read_pointer(config)
    assert state == "completed" and pointer["sha256"] == "first"


def test_unrelated_completion_cannot_authorize_rollback(history):
    config, publish = history
    receipts = publication._receipt_root(config)
    (receipts / "a.complete.json").write_bytes((receipts / "b.complete.json").read_bytes())
    with pytest.raises(ValueError, match="rollback_target_not_previously_published"):
        publish("first", "second", "c", rollback=True)
    assert publication._read_pointer(config)[0]["sha256"] == "second"


def test_malformed_pointer_rejected_before_loading(history):
    config, _ = history
    pointer = publication._read_pointer(config)[0]
    pointer["revision"] = []
    publication._pointer_path(config).write_bytes(publication._bytes(pointer))
    with pytest.raises(ValueError, match="invalid_memory_pointer"):
        publication._read_pointer(config)
