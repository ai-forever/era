"""Tests for the era.retrieval layer — query types, selection and response packing.

Tested modules:
  - query_types: wire_object()
  - query_request: _optional_budget(), prepare_selection()
  - query_response: PreparedResponse, build_response, _retrieval_counts(),
    _selection_diagnostics(), _seal_response(), _fit_response()
  - query_selection: estimate_tokens()
"""

from __future__ import annotations

import pytest
import time

# ---------------------------------------------------------------------------
# query_types
# ---------------------------------------------------------------------------

from era.retrieval.query_types import wire_object, WorkerResponse


class TestWireObject:
    def test_wire_object_returns_same_dict(self) -> None:
        d = {"key": "value"}
        assert wire_object(d) is d

    def test_wire_object_raises_on_non_dict(self) -> None:
        with pytest.raises(TypeError, match="must_be_dict"):
            wire_object("not_dict")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# query_request
# ---------------------------------------------------------------------------

from era.retrieval.query_request import _optional_budget


class TestOptionalBudget:
    def test_none_returns_none(self) -> None:
        assert _optional_budget(None, "budget") is None

    def test_valid_int(self) -> None:
        assert _optional_budget(200, "budget") == 200

    def test_below_minimum_raises(self) -> None:
        with pytest.raises(ValueError, match="invalid_budget"):
            _optional_budget(10, "budget", minimum=64)

    def test_non_int_raises(self) -> None:
        with pytest.raises(ValueError, match="invalid_budget"):
            _optional_budget(100.0, "budget")


# ---------------------------------------------------------------------------
# query_selection helpers
# ---------------------------------------------------------------------------

from era.retrieval.query_selection import estimate_tokens, missing_by_category, project_material


class TestEstimateTokens:
    def test_estimate_simple_dict(self) -> None:
        tokens = estimate_tokens({"hello": "world"})
        assert isinstance(tokens, int)
        assert tokens > 0

    def test_estimate_list(self) -> None:
        tokens = estimate_tokens([1, 2, 3])
        assert isinstance(tokens, int)

    def test_estimate_string(self) -> None:
        text = "Hello world, this is a test!"
        tokens = estimate_tokens(text)
        assert tokens > 0

    def test_estimate_zero_for_empty(self) -> None:
        # Empty string is estimated as 1 token (1 UTF-8 byte / 4 ceiling)
        assert estimate_tokens("") == 1
        # "{}" is 2 bytes → ceil(2/4) = 1
        assert estimate_tokens({}) == 1


class TestMissingByCategory:
    def test_no_missing(self) -> None:
        result = missing_by_category([])
        assert result["missing_facts"] == []
        assert result["missing_capabilities"] == []
        assert result["missing_intent"] == []

    def test_missing_by_category(self) -> None:
        checks = [
            {"kind": "predicate", "category": "applicability", "fact": "deployed", "op": "eq", "value": True},
            {"kind": "predicate", "category": "environment_capability", "fact": "kubectl", "op": "eq", "value": True},
            {"kind": "predicate", "category": "task_intent", "fact": "purpose", "op": "eq", "value": "migrate"},
        ]
        result = missing_by_category(checks)
        assert "deployed" in result["missing_facts"]
        assert "kubectl" in result["missing_capabilities"]
        assert "purpose" in result["missing_intent"]

    def test_unknown_category_defaults_to_fact(self) -> None:
        checks = [{"kind": "predicate", "category": "unknown_cat", "fact": "x", "op": "eq", "value": True}]
        result = missing_by_category(checks)
        # Unknown categories are treated as facts by the implementation
        assert "x" in result["missing_facts"]
        assert result["missing_capabilities"] == []
        assert result["missing_intent"] == []


class TestProjectMaterial:
    def test_project_material_preserves_keys(self) -> None:
        material = {
            "id": "mat-1",
            "version": 2,
            "body": "## Content",
            "body_sha256": "a" * 64,
            "required_checks": [],
            "applicability": "TRUE",
            "material_sha256": "b" * 64,
            "relevance": {"coverage": ["q1"]},
        }
        result = project_material(material)
        assert result["id"] == "mat-1"
        assert result["version"] == 2
        assert result["body"] == "## Content"

    def test_project_material_filters_fields(self) -> None:
        material = {
            "id": "mat-1",
            "version": 1,
            "body": "test",
            "body_sha256": "a" * 64,
            "required_checks": [],
            "applicability": "TRUE",
            "material_sha256": "b" * 64,
            "relevance": {"coverage": []},
            "extra_field": "should_be_removed",
        }
        result = project_material(material)
        assert "extra_field" not in result


# ---------------------------------------------------------------------------
# query_response — _retrieval_counts
# ---------------------------------------------------------------------------

from era.retrieval.query_response import (
    _retrieval_counts,
    _selection_diagnostics,
    _abstain_for_budget,
    _seal_response,
    _fit_response,
)


class TestRetrievalCounts:
    def test_default_counts(self) -> None:
        result = _retrieval_counts({})
        assert result == {"addressing_model_requests": 0, "provider_attempts": 0, "native_commands": 0}

    def test_custom_counts(self) -> None:
        result = _retrieval_counts({"retrieval_counts": {"addressing_model_requests": 3, "provider_attempts": 5}})
        assert result["addressing_model_requests"] == 3
        assert result["provider_attempts"] == 5

    def test_external_required_fields(self) -> None:
        with pytest.raises(ValueError, match="query_external_selection_counts_required"):
            _retrieval_counts({}, external=True)

    def test_external_ok(self) -> None:
        result = _retrieval_counts(
            {"retrieval_counts": {"addressing_model_requests": 1, "provider_attempts": 2}},
            external=True,
        )
        assert result["provider_attempts"] == 2

    def test_invalid_none_for_non_nullable(self) -> None:
        with pytest.raises(ValueError, match="invalid_query_backend_counts"):
            _retrieval_counts({"retrieval_counts": {"addressing_model_requests": None}})


class TestSelectionDiagnostics:
    def test_basic_diagnostics(self) -> None:
        result = {
            "rejections": {"card-1": ["reason"]},
            "root_rejections": {},
            "catalog_admission_rejections": {},
        }
        diagnostics = _selection_diagnostics(result, "trace-id", "trace-sha")
        assert diagnostics["trace_event_id"] == "trace-id"
        assert diagnostics["trace_sha256"] == "trace-sha"
        assert diagnostics["counts"]["rejections"] == 1

    def test_invalid_diagnostics_type(self) -> None:
        with pytest.raises(ValueError, match="invalid_query_backend_diagnostics"):
            _selection_diagnostics({"rejections": "not_dict"}, "tid", "tsh")


class TestAbstainForBudget:
    def test_abstain_sets_fields(self) -> None:
        response: WorkerResponse = {
            "protocol_version": "v1",
            "query_id": "q1",
            "context_revision": 1,
            "deadline": time.time() + 100,
            "environment_revision": "r1",
            "valid_until": time.time() + 100,
            "question_sha256": "a" * 64,
            "material_manifest": [],
            "clarifications": [],
            "clarification_limit_reached": False,
            "selection_diagnostics": {},
        }
        _abstain_for_budget(response)
        assert response["status"] == "abstain"
        assert response["outcome"] == "budget_exhausted"
        assert response["materials"] == []


class TestSealResponse:
    def test_seal_adds_hash(self) -> None:
        response = {
            "protocol_version": "v1",
            "query_id": "q1",
            "context_revision": 1,
            "deadline": time.time() + 100,
            "environment_revision": "r1",
            "valid_until": time.time() + 100,
            "question_sha256": "a" * 64,
            "material_manifest": [],
            "clarifications": [],
            "clarification_limit_reached": False,
            "selection_diagnostics": {},
            "response_size": {"limit_tokens": None, "charged_tokens": 0, "estimate_type": "utf8_json_bytes_div_4_ceiling"},
        }
        tokens = _seal_response(response, hash_field="response_sha256")
        assert isinstance(tokens, int)
        assert tokens > 0
        assert response["response_sha256"] != "0" * 64
        assert len(response["response_sha256"]) == 64


class TestFitResponse:
    def test_no_limit_returns_tokens(self) -> None:
        response: WorkerResponse = {
            "protocol_version": "v1",
            "query_id": "q1",
            "context_revision": 1,
            "deadline": time.time() + 100,
            "environment_revision": "r1",
            "valid_until": time.time() + 100,
            "question_sha256": "a" * 64,
            "material_manifest": [],
            "clarifications": [],
            "clarification_limit_reached": False,
            "selection_diagnostics": {},
        }
        tokens = _fit_response(response, limit=None)
        assert tokens > 0

    def test_within_budget(self) -> None:
        response: WorkerResponse = {
            "protocol_version": "v1",
            "query_id": "q1",
            "context_revision": 1,
            "deadline": time.time() + 100,
            "environment_revision": "r1",
            "valid_until": time.time() + 100,
            "question_sha256": "a" * 64,
            "material_manifest": [],
            "clarifications": [],
            "clarification_limit_reached": False,
            "selection_diagnostics": {},
        }
        tokens = _fit_response(response, limit=1_000_000)
        assert tokens > 0
