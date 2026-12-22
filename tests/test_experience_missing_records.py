"""Missing records during multi-step experience operations."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from era.experience import experience_uploads, fa


def test_task_disappears_before_assignment(monkeypatch):
    store = Mock()
    store.task.return_value = {"class_key": "example", "env": "test"}
    store.assignment.return_value = None
    monkeypatch.setattr(fa.db, "fa_records", lambda: store)
    monkeypatch.setattr(fa.db, "atomic", nullcontext)

    assert fa.assemble_agent("task") == {"born": False, "reason": "task_scope_changed"}
    store.route.assert_not_called()


@pytest.mark.parametrize(
    ("method", "error"),
    [
        ("upload_usage", "experience_upload_usage_missing"),
        ("upload", "experience_upload_missing"),
        ("part_count", "experience_part_count_missing"),
        ("part", "experience_part_missing"),
    ],
)
def test_missing_upload_records_abort_write(monkeypatch, method, error):
    store = Mock()
    store.upload_by_document.return_value = None
    store.upload_usage.return_value = (0, 0)
    store.upload.return_value = {"id": "upload", "raw_chars": 0}
    store.part_count.return_value = (0,)
    getattr(store, method).return_value = None
    monkeypatch.setattr(experience_uploads.db, "atomic", nullcontext)
    monkeypatch.setattr(experience_uploads.db, "long_experience_records", lambda: store)
    monkeypatch.setattr(experience_uploads.long_experience, "_owner", Mock())

    with pytest.raises(RuntimeError, match=error):
        experience_uploads.write_part("agent", "task", "doc", 0, "content")
    if method != "part":
        store.append_part.assert_not_called()
