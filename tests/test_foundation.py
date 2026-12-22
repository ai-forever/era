"""Tests for the era.foundation layer — the most critical infrastructure modules.

Tested modules:
  - runtime_io: canonical(), digest(), read_bounded(), is_sha256(), io_path(),
    write_new_json(), write_json(), external_path()
  - callcontext: CallContext, call_scope(), current_scope()
  - failure_codes: describe(), CodedFailure
  - autonomy_journal: cleaned()
  - domain_settings: DomainSettings, current(), bind()
  - task_status: TaskOutcome.parse(), closed_state()
  - llm_errors: LLMError, strict_bool(), redact_error()
  - operation_metrics: safe_stage_timings()
"""

from __future__ import annotations

import json
import os
import pytest
import time
from pathlib import Path
from io import BytesIO
from typing import Any

# ---------------------------------------------------------------------------
# runtime_io
# ---------------------------------------------------------------------------

from era.foundation.runtime_io import (
    canonical,
    digest,
    read_bounded,
    is_sha256,
    io_path,
    write_new_json,
    write_json,
    external_path,
)


class TestCanonical:
    def test_primitive_values(self) -> None:
        assert canonical("hello") == '"hello"'
        assert canonical(42) == "42"
        assert canonical(True) == "true"
        assert canonical(None) == "null"

    def test_sorted_keys(self) -> None:
        result = canonical({"z": 1, "a": 2, "n": 3})
        assert result == '{"a":2,"n":3,"z":1}'

    def test_list_order_preserved(self) -> None:
        result = canonical([3, 1, 2])
        assert result == "[3,1,2]"

    def test_nested_structure(self) -> None:
        obj = {"b": [3, 1], "a": {"y": 1, "x": 2}}
        result = canonical(obj)
        assert result == '{"a":{"x":2,"y":1},"b":[3,1]}'

    def test_ensure_ascii_false_utf8(self) -> None:
        result = canonical({"привет": "мир"})
        assert '"привет"' in result
        assert '"мир"' in result

    def test_allow_nan_false_raises(self) -> None:
        with pytest.raises(ValueError):
            canonical(float("nan"))


class TestDigest:
    def test_known_value(self) -> None:
        d = digest({"a": 1, "b": 2})
        assert len(d) == 64
        assert all(c in "0123456789abcdef" for c in d)

    def test_deterministic(self) -> None:
        assert digest([1, 2, 3]) == digest([1, 2, 3])

    def test_key_order_independent(self) -> None:
        assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})


class TestIsSHA256:
    @pytest.mark.parametrize(
        "value,expected",
        [
            ("a" * 64, True),
            ("0" * 64, True),
            ("abcdef0123456789" * 4, True),
            ("", False),
            ("a" * 63, False),
            ("a" * 65, False),
            ("x" + "0" * 63, False),
            ("A" + "0" * 63, False),
            (None, False),
            (123, False),
            ("g" + "0" * 63, False),
        ],
    )
    def test_is_sha256(self, value: Any, expected: bool) -> None:
        assert is_sha256(value) == expected


class TestReadBounded:
    def test_read_exact(self) -> None:
        data = b"hello world"
        buf = BytesIO(data)
        assert read_bounded(buf, 11, "too_long") == data

    def test_read_excess(self) -> None:
        buf = BytesIO(b"too long data")
        with pytest.raises(ValueError, match="too_long"):
            read_bounded(buf, 5, "too_long")

    def test_read_empty(self) -> None:
        buf = BytesIO(b"")
        assert read_bounded(buf, 10, "excess") == b""

    def test_negative_limit(self) -> None:
        buf = BytesIO(b"data")
        with pytest.raises(ValueError, match="invalid_read_limit"):
            read_bounded(buf, -1, "excess")

    def test_large_read_in_chunks(self) -> None:
        data = b"x" * 200_000
        buf = BytesIO(data)
        assert read_bounded(buf, 200_000, "excess") == data


class TestIoPath:
    def test_posix_path_passthrough(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(os, "name", "posix")
        p = io_path("/home/user/file.txt")
        assert p == Path("/home/user/file.txt")

    def test_windows_absolute(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(os, "name", "nt")
        from pathlib import PureWindowsPath
        import ntpath

        monkeypatch.setattr("era.foundation.runtime_io.Path", PureWindowsPath)
        monkeypatch.setattr(os, "path", ntpath)
        p = io_path("C:\\Users\\test\\file.txt")
        assert str(p).startswith("\\\\?\\C:\\")

    def test_windows_unc(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(os, "name", "nt")
        from pathlib import PureWindowsPath
        import ntpath

        monkeypatch.setattr("era.foundation.runtime_io.Path", PureWindowsPath)
        monkeypatch.setattr(os, "path", ntpath)
        p = io_path("\\\\server\\share\\file.txt")
        assert str(p).startswith("\\\\?\\UNC\\")


class TestExternalPath:
    def test_absolute_required(self) -> None:
        with pytest.raises(ValueError, match="absolute_working_path_required"):
            external_path("relative/path")

    def test_rejects_source_tree(self) -> None:
        # Point to a path inside the product source
        p = Path(__file__).resolve().parents[1] / "src" / "era"
        assert p.is_dir()
        with pytest.raises(ValueError, match="working_path_in_product_source"):
            external_path(str(p))

    def test_valid_absolute(self, tmp_path: Path) -> None:
        dest = tmp_path / "output"
        result = external_path(str(dest))
        assert result == dest.resolve()


class TestWriteNewJson:
    def test_create_new_file(self, tmp_path: Path) -> None:
        target = tmp_path / "test.json"
        write_new_json(target, {"key": "value"})
        data = json.loads(target.read_text(encoding="utf-8"))
        assert data == {"key": "value"}

    def test_exclusive_fails(self, tmp_path: Path) -> None:
        target = tmp_path / "test.json"
        target.write_text("{}", encoding="utf-8")
        with pytest.raises(FileExistsError):
            write_new_json(target, {"new": "data"})


class TestWriteJson:
    def test_write_and_replace(self, tmp_path: Path) -> None:
        target = tmp_path / "data.json"
        write_json(target, {"v": 1})
        assert json.loads(target.read_text(encoding="utf-8")) == {"v": 1}
        write_json(target, {"v": 2})
        assert json.loads(target.read_text(encoding="utf-8")) == {"v": 2}


# ---------------------------------------------------------------------------
# callcontext
# ---------------------------------------------------------------------------

from era.foundation.callcontext import CallContext, call_scope, current_scope
from era.foundation.llm_errors import LLMAdmissionError, LLMConfigError, LLMBudgetError


class TestCallContextAdmit:
    def test_admit_success(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("attempt-1", 100)
        assert ctx.budget.calls == 1
        assert ctx.budget.tokens == 100
        assert "attempt-1" in ctx.budget.reservations

    def test_admit_duplicate_raises(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("dup", 100)
        with pytest.raises(LLMAdmissionError, match="Duplicate"):
            ctx.admit("dup", 100)

    def test_admit_invalid_reservation_type(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        with pytest.raises(LLMConfigError, match="Invalid token"):
            ctx.admit("bad", "not_int")  # type: ignore[arg-type]

    def test_admit_deadline_reached(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() - 1)
        with pytest.raises(LLMAdmissionError, match="deadline"):
            ctx.admit("late", 100)

    def test_admit_call_limit(self) -> None:
        ctx = CallContext(max_calls=1, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("first", 100)
        with pytest.raises(LLMAdmissionError, match="call limit"):
            ctx.admit("second", 100)

    def test_admit_token_limit(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=200, deadline=time.monotonic() + 60)
        ctx.admit("first", 150)
        with pytest.raises(LLMAdmissionError, match="token limit"):
            ctx.admit("second", 100)


class TestCallContextCancel:
    def test_cancel_admission_removes_reservation(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 200)
        ctx.cancel_admission("a1", 200)
        assert ctx.budget.calls == 0
        assert ctx.budget.tokens == 0
        assert "a1" not in ctx.budget.reservations

    def test_cancel_nonexistent_is_safe(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.cancel_admission("ghost", 100)  # no error

    def test_cancel_already_completed_is_safe(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 200)
        ctx.finish(200, 100, 80, 0.01, attempt_id="a1", execution_completed=True)
        # cancellation after completion does nothing
        ctx.cancel_admission("a1", 200)  # safe

    def test_cancel_reservation_mismatch_raises(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 200)
        with pytest.raises(LLMConfigError, match="reservation"):
            ctx.cancel_admission("a1", 999)


class TestCallContextFinish:
    def test_finish_completed(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 500)
        ctx.finish(500, 200, 250, 0.05, attempt_id="a1", execution_completed=True)
        assert ctx.budget.prompt_tokens == 200
        assert ctx.budget.completion_tokens == 250
        assert ctx.budget.known_cost_usd == 0.05
        # net tokens: was 500, now 200+250 = 450, so -50
        assert ctx.budget.tokens == 500 + 200 + 250 - 500  # = 450

    def test_finish_unknown_execution(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 300)
        ctx.finish(300, 150, 100, None, attempt_id="a1", execution_completed=None)
        # status should be "unknown"
        assert ctx.budget.reservations["a1"]["status"] == "unknown"

    def test_finish_without_attempt_id_single_pending(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("only-one", 100)
        ctx.finish(100, 50, 30, 0.01, execution_completed=True)
        assert ctx.budget.prompt_tokens == 50

    def test_finish_without_attempt_id_multiple_pending_raises(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 100)
        ctx.admit("a2", 100)
        with pytest.raises(LLMConfigError, match="must identify"):
            ctx.finish(100, 50, 50, None, execution_completed=True)

    def test_finish_settlement_without_admission_raises(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        with pytest.raises(LLMConfigError, match="without admission"):
            ctx.finish(100, 50, 50, None, attempt_id="ghost", execution_completed=True)

    def test_finish_invalid_cost_raises(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 100)
        with pytest.raises(LLMConfigError, match="cost"):
            ctx.finish(100, 50, 50, float("nan"), attempt_id="a1", execution_completed=True)


class TestCallContextSnapshot:
    def test_snapshot_contains_expected_fields(self) -> None:
        ctx = CallContext(
            task_id="t1",
            operation_id="op1",
            max_calls=64,
            max_tokens=1000,
            deadline=time.monotonic() + 60,
        )
        snap = ctx.snapshot()
        assert snap["task_id"] == "t1"
        assert snap["operation_id"] == "op1"
        assert snap["calls"] == 0
        assert snap["remaining_s"] > 0

    def test_snapshot_after_admit(self) -> None:
        ctx = CallContext(max_calls=10, max_tokens=1000, deadline=time.monotonic() + 60)
        ctx.admit("a1", 200)
        snap = ctx.snapshot()
        assert snap["calls"] == 1
        assert snap["tokens"] == 200
        assert snap["unknown_execution_n"] == 1


class TestCallScope:
    def test_call_scope_binds_and_restores(self) -> None:
        assert current_scope() is None
        with call_scope(task_id="test-task", max_calls=5, max_tokens=500, timeout_s=30) as ctx:
            assert current_scope() is ctx
            assert ctx.task_id == "test-task"
            assert ctx.max_calls == 5
        assert current_scope() is None

    def test_nested_scope_inherits_parent(self) -> None:
        with call_scope(task_id="parent", max_calls=10, max_tokens=2000, timeout_s=60):
            with call_scope(phase="child", max_calls=5, max_tokens=500, timeout_s=30) as child:
                assert child.task_id == "parent"
                assert child.phase == "child"
                # child limits are capped by parent
                assert child.max_calls <= 10
                assert child.max_tokens <= 2000

    def test_invalid_limits_raises(self) -> None:
        with pytest.raises(LLMConfigError, match="Invalid LLM scope limits"):
            with call_scope(max_calls=-1, max_tokens=100, timeout_s=30):
                pass
        with pytest.raises(LLMConfigError, match="Invalid LLM scope limits"):
            with call_scope(max_calls=10, max_tokens=0, timeout_s=30):
                pass
        with pytest.raises(LLMConfigError, match="Invalid LLM scope limits"):
            with call_scope(max_calls=10, max_tokens=100, timeout_s=0):
                pass

    def test_monetary_enforcement_rejected(self) -> None:
        with pytest.raises(LLMConfigError, match="Monetary admission is unsupported"):
            CallContext(max_calls=10, max_tokens=1000, max_cost_usd=1.0, deadline=time.monotonic() + 60)


# ---------------------------------------------------------------------------
# failure_codes
# ---------------------------------------------------------------------------

from era.foundation.failure_codes import describe, CodedFailure, Recovery


class TestDescribe:
    def test_network_code(self) -> None:
        adv = describe("network", unknown=False)
        assert adv["category"] == "transport"
        assert adv["recovery"] == Recovery.INSPECT

    def test_configuration_code(self) -> None:
        adv = describe("invalid_profile", unknown=False)
        assert adv["category"] == "configuration"
        assert adv["recovery"] == Recovery.FIX_CONFIGURATION

    def test_access_denied(self) -> None:
        adv = describe("access_denied", unknown=False)
        assert adv["category"] == "access"
        assert adv["recovery"] == Recovery.REQUEST_ACCESS

    def test_stale_code(self) -> None:
        adv = describe("query_response_stale_requires_new_query", unknown=False)
        assert adv["category"] == "task"
        assert adv["recovery"] == Recovery.REFRESH_TASK

    def test_conflict_code(self) -> None:
        adv = describe("operation_conflict", unknown=False)
        assert adv["category"] == "conflict"
        assert adv["recovery"] == Recovery.READ_RECEIPT

    def test_model_code(self) -> None:
        adv = describe("llm_error", unknown=False)
        assert adv["category"] == "model"
        assert adv["recovery"] == Recovery.INSPECT

    def test_protocol_error(self) -> None:
        adv = describe("protocol_error", unknown=False)
        assert adv["category"] == "input"
        assert adv["recovery"] == Recovery.CORRECT_INPUT

    def test_unknown_code(self) -> None:
        adv = describe("mystery_code", unknown=True)
        assert adv["category"] == "outcome_unknown"
        assert adv["recovery"] == Recovery.READ_RECEIPT

    def test_unknown_code_without_flag(self) -> None:
        adv = describe("mystery_code", unknown=False)
        assert adv["category"] == "operation"
        assert adv["recovery"] == Recovery.INSPECT

    def test_coded_failure(self) -> None:
        exc = CodedFailure("something broke")
        exc.code = "test_code"
        assert isinstance(exc, RuntimeError)
        assert str(exc) == "something broke"


# ---------------------------------------------------------------------------
# autonomy_journal
# ---------------------------------------------------------------------------

from era.foundation.autonomy_journal import cleaned


class TestCleaned:
    def test_cleaned_redacts_api_key_in_dict(self) -> None:
        result = cleaned({"api_key": "sk-secret-value-here"})
        assert result["api_key"] == "[redacted]"

    def test_cleaned_redacts_authorization(self) -> None:
        result = cleaned({"Authorization": "Bearer secret-token"})
        assert result["Authorization"] == "[redacted]"

    def test_cleaned_redacts_password(self) -> None:
        result = cleaned({"password": "hunter2"})
        assert result["password"] == "[redacted]"

    def test_cleaned_keeps_normal_fields(self) -> None:
        result = cleaned({"name": "John", "age": 30})
        assert result == {"name": "John", "age": 30}

    def test_cleaned_redacts_bearer_token_in_string(self) -> None:
        result = cleaned("Authorization: Bearer eyJtoken.eyJpayload.signature")
        assert "Bearer [redacted]" in result

    def test_cleaned_redacts_sk_prefix(self) -> None:
        result = cleaned("my key is sk-abc123def456ghi")
        assert result == "my key is [redacted]"

    def test_cleaned_nested_dict(self) -> None:
        data = {"config": {"api_key": "secret123"}, "name": "test"}
        result = cleaned(data)
        assert result["config"]["api_key"] == "[redacted]"
        assert result["name"] == "test"

    def test_cleaned_list(self) -> None:
        result = cleaned([{"secret": "my-api-key"}, "hello"])
        assert result[0]["secret"] == "[redacted]"
        assert result[1] == "hello"

    def test_cleaned_primitives(self) -> None:
        assert cleaned(42) == 42
        assert cleaned(3.14) == 3.14
        assert cleaned(None) is None
        assert cleaned(True) is True


# ---------------------------------------------------------------------------
# domain_settings
# ---------------------------------------------------------------------------

from era.foundation.domain_settings import DomainSettings, current, bind


class TestDomainSettings:
    def test_from_environment_defaults(self) -> None:
        settings = DomainSettings.from_environment({})
        assert settings.min_co_applied == "3"
        assert settings.journal_evidence_chars == "8000"
        assert settings.practice_protocol == "addressed-v1"

    def test_from_environment_custom(self) -> None:
        env = {
            "ERA_CONDENSE_MIN_CO": "5",
            "ERA_JOURNAL_EVIDENCE_CHARS": "4000",
            "ERA_PRACTICE_PROTOCOL": "legacy-v2",
        }
        settings = DomainSettings.from_environment(env)
        assert settings.min_co_applied == "5"
        assert settings.journal_evidence_chars == "4000"
        assert settings.practice_protocol == "legacy-v2"

    def test_bind_context(self) -> None:
        ds = DomainSettings.from_environment({"ERA_CONDENSE_MIN_CO": "7"})
        with bind(ds) as bound:
            assert bound.min_co_applied == "7"
            assert current().min_co_applied == "7"
        # After exit, current() returns default
        assert current().min_co_applied == "3"

    def test_bind_restores_previous(self) -> None:
        ds1 = DomainSettings.from_environment({"ERA_CONDENSE_MIN_CO": "7"})
        ds2 = DomainSettings.from_environment({"ERA_CONDENSE_MIN_CO": "9"})
        with bind(ds1):
            with bind(ds2) as inner:
                assert inner.min_co_applied == "9"
            assert current().min_co_applied == "7"


# ---------------------------------------------------------------------------
# task_status
# ---------------------------------------------------------------------------

from era.foundation.task_status import TaskOutcome, QueryTaskState


class TestTaskOutcome:
    def test_parse_string(self) -> None:
        assert TaskOutcome.parse("success") == TaskOutcome.SUCCESS
        assert TaskOutcome.parse("failure") == TaskOutcome.FAILURE
        assert TaskOutcome.parse("unknown") == TaskOutcome.UNKNOWN
        assert TaskOutcome.parse("interrupted") == TaskOutcome.INTERRUPTED

    def test_parse_enum(self) -> None:
        assert TaskOutcome.parse(TaskOutcome.SUCCESS) == TaskOutcome.SUCCESS

    def test_parse_invalid_raises(self) -> None:
        with pytest.raises(ValueError, match="invalid_task_outcome"):
            TaskOutcome.parse("bogus")
        with pytest.raises(ValueError, match="invalid_task_outcome"):
            TaskOutcome.parse(42)  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "outcome,expected_state",
        [
            (TaskOutcome.SUCCESS, QueryTaskState.COMPLETE),
            (TaskOutcome.FAILURE, QueryTaskState.COMPLETE),
            (TaskOutcome.UNKNOWN, QueryTaskState.COMPLETE),
            (TaskOutcome.INTERRUPTED, QueryTaskState.INTERRUPTED),
        ],
    )
    def test_closed_state(self, outcome: TaskOutcome, expected_state: QueryTaskState) -> None:
        assert outcome.closed_state() == expected_state


# ---------------------------------------------------------------------------
# llm_errors
# ---------------------------------------------------------------------------

from era.foundation.llm_errors import (
    LLMError,
    LLMNetworkError,
    LLMSchemaError,
    LLMJSONError,
    strict_bool,
    redact_error,
)


class TestLLMErrors:
    def test_llm_error_defaults(self) -> None:
        e = LLMError("msg")
        assert e.error_type == "llm_error"
        assert e.retryable is False

    def test_network_error_defaults(self) -> None:
        e = LLMNetworkError("network")
        assert e.error_type == "network"
        assert e.retryable is True
        assert e.net_loss is True

    @pytest.mark.parametrize(
        "exc,expected_code",
        [
            (LLMError("err"), "llm_error"),
            (LLMNetworkError("net"), "network"),
            (LLMConfigError("cfg"), "configuration"),
            (LLMSchemaError("sch"), "response_schema"),
            (LLMJSONError("json", reason="syntax"), "model_json"),
            (LLMBudgetError("budget"), "budget"),
            (LLMAdmissionError("admit"), "budget"),
            (RuntimeError("raw"), None),
        ],
    )
    def test_redact_error(self, exc: BaseException, expected_code: str | None) -> None:
        result = redact_error(exc)
        if expected_code:
            assert f"({expected_code})" in result
        else:
            assert "Operation failed" in result


class TestStrictBool:
    def test_strict_bool_true(self) -> None:
        assert strict_bool(True) is True

    def test_strict_bool_false(self) -> None:
        assert strict_bool(False) is False

    @pytest.mark.parametrize("bad", [None, 1, 0, "true", "false", [], {}])
    def test_strict_bool_rejects_non_bool(self, bad: Any) -> None:
        with pytest.raises(LLMSchemaError, match="boolean"):
            strict_bool(bad)


# ---------------------------------------------------------------------------
# operation_metrics (safe_stage_timings)
# ---------------------------------------------------------------------------

from era.foundation.operation_metrics import stage


class TestStageDecorator:
    def test_stage_context_success(self) -> None:
        with stage("test_stage", count=1) as fields:
            fields["count"] = 2
        # The stage ran without error, values are updated

    def test_stage_context_exception(self) -> None:
        class TestError(Exception):
            pass

        with pytest.raises(TestError):
            with stage("test_stage"):
                raise TestError()


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

from era.foundation.config import (
    configure_process,
    process_domain_settings,
    role_models,
    bind_role_models,
    RoleModels,
)


class TestConfigureProcess:
    # Since configure_process is a process-level singleton (global _process_settings),
    # subsequent tests may see the side effects of earlier calls. To keep tests
    # hermetic, we use monkeypatch to clear the internal state before each test.

    def test_configure_with_data_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("era.foundation.config._process_settings", None)
        configure_process({}, data_dir=tmp_path)
        from era.foundation import config as cfg

        assert cfg.DATA_DIR == tmp_path
        assert cfg.DB_PATH == tmp_path / "era.db"
        assert cfg.OUTPUTS_DIR == tmp_path / "era-outputs"

    def test_configure_with_profile(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("era.foundation.config._process_settings", None)
        env = {"ERA_DATA_DIR": str(tmp_path), "ERA_PROFILE": "test-profile"}
        configure_process(env)
        from era.foundation import config as cfg

        assert cfg.PROFILE == "test-profile"
        assert cfg.DB_PATH == tmp_path / "era-test-profile.db"

    def test_invalid_profile_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("era.foundation.config._process_settings", None)
        with pytest.raises(ValueError, match="invalid_era_profile"):
            configure_process({"ERA_PROFILE": "bad/profile!"})

    @pytest.mark.parametrize("value", ['["relative"]', "[null]", "{}"])
    def test_invalid_file_read_roots(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str) -> None:
        monkeypatch.setattr("era.foundation.config._process_settings", None)
        with pytest.raises(ValueError, match="file_read_roots_must_be_absolute_paths"):
            configure_process({"ERA_FILE_READ_ROOTS_JSON": value}, data_dir=tmp_path)

    def test_process_domain_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("era.foundation.config._process_settings", None)
        monkeypatch.setenv("ERA_CONDENSE_MIN_CO", "5")
        monkeypatch.setenv("ERA_JOURNAL_EVIDENCE_CHARS", "3000")
        result = process_domain_settings()
        assert result.get("ERA_CONDENSE_MIN_CO") == "5"
        assert result.get("ERA_JOURNAL_EVIDENCE_CHARS") == "3000"


class TestRoleModels:
    def test_default_role_models(self) -> None:
        models = role_models()
        assert models.strong == "fa"
        assert models.fast == "fa"
        assert models.verifier == "verifier"

    def test_bind_role_models(self) -> None:
        custom = RoleModels(
            strong="gpt-6",
            fast="gpt-5",
            foundation="gpt-6",
            verifier="gpt-6",
            worker_tiers=(("легкая", "gpt-5"),),
            judge_panel=(("strict", "gpt-6"),),
        )
        with bind_role_models(custom):
            models = role_models()
            assert models.strong == "gpt-6"
        # after exit returns to defaults
        assert role_models().strong == "fa"
