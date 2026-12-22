"""Failures keep a short, safe cause: where they failed, never what the request said."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from era.foundation.failure_codes import error_detail, provider_error_code
from era.foundation.llm_errors import LLMError
from era.hosts import owner_stage_cli
from era.hosts.owner_evolution import OwnerEvolution, OwnerEvolutionError, read_stage_status
from era.models.http_model_transport import _error_code

SOURCE = "a" * 64


class TestErrorDetail:
    def test_http_error_with_provider_code(self) -> None:
        error = LLMError("Provider rejected the request", error_type="http_error", status_code=400, provider_code="invalid_json_schema")
        assert error_detail(error) == "http_400:invalid_json_schema:LLMError"

    def test_era_code_message_is_kept(self) -> None:
        assert error_detail(ValueError("declared_learning_database_missing")) == "declared_learning_database_missing:ValueError"

    def test_free_text_is_reduced_to_the_class(self) -> None:
        assert error_detail(ValueError("customer ivanov paid 1250.50 to account 4081")) == "ValueError"

    def test_sqlstate_is_included(self) -> None:
        class Database(Exception):
            sqlstate = "42702"

        assert error_detail(Database('column reference "n_events" is ambiguous')) == "sqlstate_42702:Database"

    def test_unsafe_attributes_are_ignored(self) -> None:
        error = LLMError("x y", provider_code="has spaces and 'quotes'")
        assert error_detail(error) == "LLMError"

    def test_length_is_bounded(self) -> None:
        assert len(error_detail(ValueError("a" * 5000))) <= 200


class TestProviderErrorCode:
    @pytest.mark.parametrize(
        "body,expected",
        [
            ({"error": {"code": 400, "message": "secret text", "metadata": {"provider_error_code": "invalid_json_schema", "raw": "x"}}}, "invalid_json_schema"),
            ({"error": {"code": 404, "message": "No endpoints found"}}, "404"),
            ({"error": {"type": "invalid_request_error", "message": "m"}}, "invalid_request_error"),
            ({"error": {"code": "has space"}}, None),
            ({"error": "text"}, None),
            ([], None),
            (None, None),
        ],
    )
    def test_only_a_short_code_is_taken(self, body, expected) -> None:
        assert provider_error_code(body) == expected

    def test_failed_reply_is_read_with_a_bound(self) -> None:
        reply = httpx.Response(400, content=json.dumps({"error": {"metadata": {"provider_error_code": "invalid_json_schema"}}, "pad": "x" * 100000}).encode())
        assert asyncio.run(_error_code(reply)) in ("invalid_json_schema", None)

    def test_unparsable_reply_gives_nothing(self) -> None:
        assert asyncio.run(_error_code(httpx.Response(502, content=b"<html>bad gateway</html>"))) is None


class TestStageReceipt:
    def test_failed_stage_records_its_cause(self, tmp_path) -> None:
        owner = OwnerEvolution(tmp_path / "journal", learning_root=tmp_path / "learning", learning=True, frozen=False, namespace="team", source_sha256=SOURCE)

        def runner(request: dict) -> dict:
            raise OwnerEvolutionError("declared_learning_database_missing")

        runner.execution_mode = "existing_core_standalone"  # type: ignore[attr-defined]
        scope = {"namespace": "team", "target_ids": ["art_1"], "whole_learning_root": False, "arguments": {}}
        receipt = owner.run("condensation_stage:t1", "condense", scope=scope, policy={"max_calls": 1}, runner=runner)
        assert receipt["state"] == "unknown" and receipt["reason"] == "stage_interrupted_or_invalid"
        assert receipt["cause"] == "declared_learning_database_missing:OwnerEvolutionError"
        again = read_stage_status(tmp_path / "journal", namespace="team", operation_id="condensation_stage:t1")
        assert again["cause"] == receipt["cause"]


class TestCommandLine:
    def test_relative_request_path_is_resolved(self, tmp_path, monkeypatch, capsys) -> None:
        monkeypatch.chdir(tmp_path)
        assert owner_stage_cli.main(["status", "--request", "missing.json"]) == 2
        result = json.loads(capsys.readouterr().out)
        assert result["reason"] == "owner_request_invalid_or_unavailable"
        # The file does not exist, but the path itself is no longer what is rejected.
        assert result["detail"].startswith("FileNotFoundError") or "absolute" not in result["detail"]
        assert "absolute_working_path_required" not in result["detail"]

    def test_rejection_names_the_cause(self, tmp_path, capsys) -> None:
        request = tmp_path / "request.json"
        request.write_text(json.dumps({"schema": "wrong"}), "utf-8")
        assert owner_stage_cli.main(["status", "--request", str(request)]) == 2
        result = json.loads(capsys.readouterr().out)
        assert result["detail"] == "explicit_owner_learning_request_required:OwnerEvolutionError"
