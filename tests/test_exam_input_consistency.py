"""Paired exams use the same observations and reject inconsistent input."""

from unittest.mock import Mock

import pytest

from era.experience import exam_inputs, tools_env


@pytest.fixture
def exam(monkeypatch):
    monkeypatch.setattr(exam_inputs.config, "exam_input_files_json", lambda: "[]")
    monkeypatch.setattr(exam_inputs.config, "exam_input_revision", lambda: "")
    return exam_inputs.ExamInputs()


def test_response_reused_only_during_measurement(exam):
    fetch = Mock(side_effect=["first", "second"])

    def read():
        return exam_inputs.call_tool("web_fetch", {"url": "example"}, fetch)

    assert exam.measure(read, 0) == exam.measure(read, 0) == "first"
    assert read() == "second"
    assert fetch.call_count == 2


def test_changed_input_invalidates_exam(exam, tmp_path, monkeypatch):
    monkeypatch.setattr(tools_env, "file_read_roots", lambda: [tmp_path])
    path = tmp_path / "sample.txt"
    path.write_text("before", encoding="utf8")
    exam.measure(lambda: exam_inputs.call_tool("files_read", {"path": str(path), "offset": 0}, tools_env.files_read), 0)
    assert exam.valid()
    path.write_text("after", encoding="utf8")
    assert not exam.valid()


def test_listing_pages_and_full_listing_agree(tmp_path, monkeypatch):
    monkeypatch.setattr(tools_env, "file_read_roots", lambda: [tmp_path])
    for name in ("b.txt", "a.txt"):
        (tmp_path / name).touch()
    first = tools_env.files_list(limit=1)
    last = tools_env.files_list(offset=first["next_offset"], revision=first["revision"])
    assert first["entries"] + last["entries"] == tools_env.files_list(offset=None)
