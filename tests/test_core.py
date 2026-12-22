"""Tests for the era.core layer — card contracts and section policy.

Tested modules:
  - card_contract: evaluate(), predicate(), label(), validate_card_contract(),
    create_reviewed_version(), validate_query_catalog(), validate_delivery_card()
  - section_policy: global_receipt(), global_contract(), validate_contract(),
    dependencies(), readiness()
"""

from __future__ import annotations

import math
import pytest
import time
from typing import Any

# ---------------------------------------------------------------------------
# card_contract
# ---------------------------------------------------------------------------

from era.core.card_contract import (
    evaluate,
    predicate,
    label,
    primitive,
    validate_card_contract,
    create_reviewed_version,
    validate_query_catalog,
    validate_delivery_card,
    beacon_of,
    SCHEMA,
    POLICY_REVISION,
    RELEVANCE_POLICY,
)


class TestLabel:
    @pytest.mark.parametrize(
        "input_val,expected",
        [
            ("Hello World", "hello world"),
            ("  HELLO   WORLD  ", "hello world"),
            ("TestCase", "testcase"),
            ("A" * 500, "a" * 500),
        ],
    )
    def test_label_normalizes(self, input_val: str, expected: str) -> None:
        assert label(input_val) == expected

    @pytest.mark.parametrize(
        "bad",
        ["", "   ", None, 42, "x" * 501],
    )
    def test_invalid_label_raises(self, bad: Any) -> None:
        with pytest.raises(ValueError, match="invalid_contract_label"):
            label(bad)


class TestPrimitive:
    @pytest.mark.parametrize(
        "value,expected",
        [
            (None, True),
            ("hello", True),
            (True, True),
            (42, True),
            (3.14, True),
            (math.inf, False),
            (float("nan"), False),
            ([], False),
            ({}, False),
        ],
    )
    def test_primitive(self, value: Any, expected: bool) -> None:
        assert primitive(value) == expected


class TestPredicate:
    def test_valid_eq_predicate(self) -> None:
        result = predicate({"fact": "status", "op": "eq", "value": "active"})
        assert result["fact"] == "status"
        assert result["op"] == "eq"
        assert result["value"] == "active"

    def test_valid_exists_predicate(self) -> None:
        result = predicate({"fact": "feature_x", "op": "exists"})
        assert result["op"] == "exists"
        assert result["value"] is True

    def test_valid_in_predicate(self) -> None:
        result = predicate({"fact": "color", "op": "in", "value": ["red", "blue"]})
        assert result["op"] == "in"
        assert result["value"] == ["red", "blue"]

    def test_valid_gte_predicate(self) -> None:
        result = predicate({"fact": "count", "op": "gte", "value": 5})
        assert result["op"] == "gte"
        assert result["value"] == 5

    def test_invalid_op(self) -> None:
        with pytest.raises(ValueError, match="invalid_contract_predicate"):
            predicate({"fact": "x", "op": "invalid_op", "value": 1})

    def test_exists_with_wrong_value(self) -> None:
        with pytest.raises(ValueError, match="invalid_exists_predicate"):
            predicate({"fact": "x", "op": "exists", "value": False})

    def test_in_invalid_type(self) -> None:
        with pytest.raises(ValueError, match="invalid_in_predicate"):
            predicate({"fact": "x", "op": "in", "value": "not_a_list"})

    def test_gte_with_string(self) -> None:
        with pytest.raises(ValueError, match="invalid_predicate_value"):
            predicate({"fact": "x", "op": "gte", "value": "string"})


class TestEvaluate:
    def test_eq_true(self) -> None:
        assert evaluate({"fact": "status", "op": "eq", "value": "active"}, {"status": "active"}) == "TRUE"

    def test_eq_false_type_mismatch(self) -> None:
        assert evaluate({"fact": "status", "op": "eq", "value": "active"}, {"status": True}) == "FALSE"

    def test_eq_false_value_mismatch(self) -> None:
        assert evaluate({"fact": "status", "op": "eq", "value": "active"}, {"status": "inactive"}) == "FALSE"

    def test_ne_true(self) -> None:
        assert evaluate({"fact": "status", "op": "ne", "value": "active"}, {"status": "inactive"}) == "TRUE"

    def test_ne_false(self) -> None:
        assert evaluate({"fact": "status", "op": "ne", "value": "active"}, {"status": "active"}) == "FALSE"

    def test_exists_true(self) -> None:
        assert evaluate({"fact": "feature_x", "op": "exists"}, {"feature_x": "anything"}) == "TRUE"

    def test_in_true(self) -> None:
        assert evaluate({"fact": "color", "op": "in", "value": ["red", "blue"]}, {"color": "blue"}) == "TRUE"

    def test_in_false(self) -> None:
        assert evaluate({"fact": "color", "op": "in", "value": ["red", "blue"]}, {"color": "green"}) == "FALSE"

    def test_gte_true(self) -> None:
        assert evaluate({"fact": "score", "op": "gte", "value": 5}, {"score": 7}) == "TRUE"

    def test_gte_false(self) -> None:
        assert evaluate({"fact": "score", "op": "gte", "value": 5}, {"score": 3}) == "FALSE"

    def test_lte_true(self) -> None:
        assert evaluate({"fact": "count", "op": "lte", "value": 10}, {"count": 5}) == "TRUE"

    def test_unknown_when_missing(self) -> None:
        assert evaluate({"fact": "missing", "op": "eq", "value": "anything"}, {}) == "UNKNOWN"

    def test_unknown_when_type_mismatch_for_comparison(self) -> None:
        assert evaluate({"fact": "score", "op": "gte", "value": 5}, {"score": "high"}) == "UNKNOWN"

    def test_field_value_is_none(self) -> None:
        # None as value returns UNKNOWN (line 59 of card_contract)
        assert evaluate({"fact": "x", "op": "eq", "value": "val"}, {"x": None}) == "UNKNOWN"


class TestBeaconOf:
    def test_beacon_from_field(self) -> None:
        card = {"beacon": {"pre": [], "post": []}}
        assert beacon_of(card) == {"pre": [], "post": []}

    def test_beacon_from_json_field(self) -> None:
        card = {"beacon_json": '{"name": "test"}'}
        assert beacon_of(card) == {"name": "test"}

    def test_beacon_prefers_beacon_over_json(self) -> None:
        card = {"beacon": {"from": "beacon"}, "beacon_json": '{"from": "json"}'}
        assert beacon_of(card) == {"from": "beacon"}

    def test_beacon_none_raises(self) -> None:
        with pytest.raises((ValueError, TypeError)):
            beacon_of({"beacon": "not_a_dict"})


class TestValidateDeliveryCard:
    def test_valid_card(self) -> None:
        card = {
            "id": "test-card",
            "version": 1,
            "body": "Some material body text",
            "dependencies": [],
            "conflicts": [],
        }
        deps, conflicts = validate_delivery_card(card)
        assert deps == []
        assert conflicts == []

    def test_missing_body(self) -> None:
        with pytest.raises(ValueError, match="invalid_material_body"):
            validate_delivery_card({"id": "x", "version": 1})

    def test_body_not_string(self) -> None:
        with pytest.raises(ValueError, match="invalid_material_body"):
            validate_delivery_card({"id": "x", "version": 1, "body": 42})

    def test_invalid_conflicts(self) -> None:
        card = {"id": "x", "version": 1, "body": "text", "conflicts": [42]}
        with pytest.raises(ValueError, match="invalid_query_conflicts"):
            validate_delivery_card(card)


class TestValidateCardContract:
    def test_no_contract_no_conditions(self) -> None:
        card = {"id": "x", "version": 1, "body": "text", "beacon": {"pre": []}}
        result = validate_card_contract(card)
        assert result["reviewed"] is False
        assert result["schema"] == SCHEMA
        assert result["conditions"] == []

    def test_no_contract_with_freeform_preconditions(self) -> None:
        card = {"id": "x", "version": 1, "body": "text", "preconditions": "needs X"}
        result = validate_card_contract(card)
        assert result["reviewed"] is False
        assert result["review_required"] is True
        assert "freeform_without_formal_preconditions" in result["warnings"]

    def test_valid_reviewed_contract(self) -> None:
        card = _make_reviewed_card()
        result = validate_card_contract(card)
        assert result["reviewed"] is True
        assert result["review_required"] is False
        assert len(result["conditions"]) > 0

    def test_invalid_card_type(self) -> None:
        with pytest.raises(ValueError, match="invalid_card"):
            validate_card_contract("not_a_dict")  # type: ignore[arg-type]

    def test_invalid_contract_schema(self) -> None:
        card = {"id": "x", "version": 2, "body": "text", "query_contract": {"schema": "wrong"}}
        with pytest.raises(ValueError, match="invalid_query_card_contract"):
            validate_card_contract(card)

    def test_unreviewed_contract(self) -> None:
        card = {
            "id": "x",
            "version": 2,
            "body": "text",
            "query_contract": {
                "schema": SCHEMA,
                "review": {"status": "draft", "reviewer": "", "rationale": "", "freeform_disposition": ""},
                "conditions": [],
                "relevance": {"policy": RELEVANCE_POLICY, "anchors": [], "coverage_terms": {}},
                "source": {"id": "x", "version": 1, "sha256": "a" * 64},
            },
        }
        with pytest.raises(ValueError, match="unreviewed_card_contract"):
            validate_card_contract(card)


class TestCreateReviewedVersion:
    def test_create_new_version(self) -> None:
        source = {"id": "card-1", "version": 3}
        conditions = [{"id": "cond-1", "category": "task_intent", "fact": "goal", "op": "eq", "value": "deploy", "check": "Verify the goal."}]
        relevance = {"policy": RELEVANCE_POLICY, "anchors": ["deploy"], "coverage_terms": {}}
        result = create_reviewed_version(source, conditions=conditions, relevance=relevance, reviewer="owner", rationale="Approved")
        assert result["version"] == 4
        assert result["query_contract"]["schema"] == SCHEMA
        assert result["query_contract"]["review"]["reviewer"] == "owner"
        assert result["query_contract"]["source"]["id"] == "card-1"
        assert result["query_contract"]["source"]["version"] == 3

    def test_invalid_source_no_version(self) -> None:
        with pytest.raises(ValueError, match="source_card_requires_version"):
            create_reviewed_version(
                {"id": "x"}, conditions=[], relevance={"policy": RELEVANCE_POLICY, "anchors": [], "coverage_terms": {}}, reviewer="x", rationale="x"
            )


def _make_reviewed_card(card_id: str = "card-1", version: int = 2, source_version: int = 1) -> dict:
    """Helper to create a valid reviewed card for testing."""
    return {
        "id": card_id,
        "version": version,
        "body": "## Test material\n\nThis is guidance about deploying the app.",
        "status": "accepted",
        "accepted": True,
        "provenance_valid": True,
        "rights_valid": True,
        "cohort_valid": True,
        "source_valid": True,
        "validity_valid": True,
        "eligible": True,
        "query_contract": {
            "schema": SCHEMA,
            "review": {
                "status": "reviewed",
                "reviewer": "owner-1",
                "rationale": "Reviewed and approved",
                "freeform_disposition": "formalized",
            },
            "conditions": [
                {
                    "id": "cond-1",
                    "category": "task_intent",
                    "fact": "intent",
                    "op": "eq",
                    "value": "deploy",
                    "check": "Verify intent is deploy.",
                }
            ],
            "relevance": {
                "policy": RELEVANCE_POLICY,
                "anchors": ["deploy"],
                "coverage_terms": {},
            },
            "source": {
                "id": card_id,
                "version": source_version,
                "sha256": "0" * 64,
            },
        },
        "catalog_admission": {
            "schema": "era-query-catalog-admission-v1",
            "reviewed_at": 1000000.0,
            "source_snapshot": "snap-1",
            "source_file_sha256": "1" * 64,
            "source_card_sha256": "0" * 64,
            "review_manifest_sha256": "3" * 64,
            "eligible_source_version": source_version,
            "admitted_card_sha256": None,  # computed dynamically
            "evidence": {
                "accepted": True,
                "provenance": {"approved": True, "evidence_ref": "ev-1"},
                "rights": {"approved": True, "evidence_ref": "ev-2"},
                "cohort": {"approved": True, "evidence_ref": "ev-3"},
                "validity": {"approved": True, "evidence_ref": "ev-4"},
            },
            "dependency_version_review": {},
        },
        "beacon": {
            "pre": [],
            "post": [],
            "dependencies": [],
            "address": {"goal": "deploy", "relation": "how-to"},
        },
        "preconditions": "",
    }


class TestValidateQueryCatalog:
    def _make_catalog(self, card: dict, now: float, built_as_of: float | None = None) -> dict:
        """Helper to build a complete, consistent catalog dict."""
        from era.foundation.runtime_io import digest as _digest

        card_copy = {k: v for k, v in card.items() if k != "catalog_admission"}
        card["catalog_admission"]["admitted_card_sha256"] = _digest(card_copy)
        built = built_as_of if built_as_of is not None else now - 10
        if card.get("catalog_admission"):
            card["catalog_admission"]["reviewed_at"] = built
        return {
            "schema": "era-query-catalog-v2",
            "policy_versions": {
                "selector": POLICY_REVISION,
                "card_contract": SCHEMA,
                "relevance": RELEVANCE_POLICY,
                "admission": "era-query-catalog-admission-v1",
            },
            "revision": "rev-1",
            "reviewer": "owner-1",
            "built_as_of": built,
            "source": {"snapshot_id": "snap-1", "sha256": "1" * 64},
            "review_manifest_sha256": "3" * 64,
            "cards": [card],
            "held_for_review": [],
            "eligible_versions": {"card-1": 2},
            "source_eligible_versions": {"card-1": 1},
            "counts": {"source": 1, "admitted_new_versions": 1, "held_for_review": 0},
            "all_source_cards_migrated": True,
        }

    def test_valid_catalog(self) -> None:
        now = time.time()
        card = _make_reviewed_card()
        catalog = self._make_catalog(card, now)
        result = validate_query_catalog(catalog, now=now)
        assert len(result["cards"]) == 1
        assert result["admitted_count"] == 1
        assert result["rejections"] == {}

    def test_expired_card(self) -> None:
        now = time.time()
        card = _make_reviewed_card()
        card["valid_until"] = now - 100  # expired
        catalog = self._make_catalog(card, now)
        result = validate_query_catalog(catalog, now=now)
        assert len(result["cards"]) == 0
        assert "card-1" in result["rejections"]
        assert "source_expired" in result["rejections"]["card-1"]

    def test_future_card(self) -> None:
        now = time.time()
        card = _make_reviewed_card()
        card["valid_from"] = now + 100  # not yet valid
        catalog = self._make_catalog(card, now)
        result = validate_query_catalog(catalog, now=now)
        assert len(result["cards"]) == 0
        assert "card-1" in result["rejections"]
        assert "source_not_yet_valid" in result["rejections"]["card-1"]


# ---------------------------------------------------------------------------
# section_policy
# ---------------------------------------------------------------------------

from era.core.section_policy import (
    global_receipt,
    global_contract,
    validate_contract,
    dependencies,
    readiness,
)


def _make_part(index: int = 0) -> dict:
    return {
        "start": 0,
        "end": 100,
        "metadata": {"title": f"Section {index}", "required_parts": []},
        "votes": [
            {"judge": "j1", "verdict": "принять", "certainty": 1.0},
            {"judge": "j2", "verdict": "принять", "certainty": 1.0},
            {"judge": "j3", "verdict": "принять", "certainty": 1.0},
        ],
    }


class TestGlobalReceipt:
    def test_valid_receipt(self) -> None:
        parts = [_make_part(0), _make_part(1)]
        raw = "Some instruction text here"
        value = {
            "verdict": "принять",
            "reason": "Good",
            "source_sha256": "a" * 64,
            "covered_parts": [0, 1],
            "global_required_parts": [0],
            "blocked_parts": [],
            "global_obligations": [],
        }
        result = global_receipt(value, source_sha256="a" * 64, parts=parts, raw=raw)
        assert result["verdict"] == "принять"

    def test_receipt_wrong_keys(self) -> None:
        with pytest.raises(ValueError, match="global_review_exact_fields_required"):
            global_receipt({"verdict": "принять"}, source_sha256="a" * 64, parts=[], raw="")

    def test_receipt_incomplete_coverage(self) -> None:
        value = {
            "verdict": "принять",
            "reason": "Good",
            "source_sha256": "a" * 64,
            "covered_parts": [0],
            "global_required_parts": [],
            "blocked_parts": [],
            "global_obligations": [],
        }
        parts = [_make_part(0), _make_part(1)]
        with pytest.raises(ValueError, match="global_review_incomplete_source_coverage"):
            global_receipt(value, source_sha256="a" * 64, parts=parts, raw="")


class TestGlobalContract:
    def test_verified_contract(self) -> None:
        parts = [_make_part(0), _make_part(1)]
        judges = ["j1", "j2", "j3"]
        votes = [
            {
                "judge": judges[i],
                "verdict": "принять",
                "global_required_parts": [0],
                "blocked_parts": [],
                "global_obligations": [],
                "covered_parts": [0, 1],
                "source_sha256": "s" * 64,
                "reason": "ok",
            }
            for i in range(3)
        ]
        contract = global_contract(votes, parts, "s" * 64)
        assert contract["status"] == "verified"
        assert contract["schema"] == "global-contract-v2"

    def test_contract_with_dissent(self) -> None:
        parts = [_make_part(0)]
        votes = [
            {
                "judge": "j1",
                "verdict": "принять",
                "global_required_parts": [],
                "blocked_parts": [],
                "global_obligations": [],
                "covered_parts": [0],
                "source_sha256": "s" * 64,
                "reason": "ok",
            },
            {
                "judge": "j2",
                "verdict": "принять",
                "global_required_parts": [],
                "blocked_parts": [],
                "global_obligations": [],
                "covered_parts": [0],
                "source_sha256": "s" * 64,
                "reason": "ok",
            },
            {
                "judge": "j3",
                "verdict": "отклонить",
                "global_required_parts": [],
                "blocked_parts": [],
                "global_obligations": [],
                "covered_parts": [0],
                "source_sha256": "s" * 64,
                "reason": "nope",
            },
        ]
        contract = global_contract(votes, parts, "s" * 64)
        assert contract["status"] == "pending"


class TestValidateContract:
    def test_valid_contract_ok(self) -> None:
        parts = [_make_part(0), _make_part(1)]
        votes = [
            {
                "judge": f"j{i}",
                "verdict": "принять",
                "global_required_parts": [],
                "blocked_parts": [],
                "global_obligations": [],
                "covered_parts": [0, 1],
                "source_sha256": "s" * 64,
                "reason": "ok",
            }
            for i in range(3)
        ]
        contract = global_contract(votes, parts, "s" * 64)
        # Should not raise
        validate_contract(contract, "s" * 64, 2)

    def test_invalid_contract_wrong_hash(self) -> None:
        contract = {
            "schema": "global-contract-v2",
            "source_sha256": "badhash",
            "covered_parts": [0, 1],
            "status": "verified",
            "required_parts": [],
            "blocked_parts": [],
            "obligations": [],
            "review_policy": "all-parts-covered-no-unresolved-global-dissent-v2",
            "sha256": "f" * 64,
        }
        with pytest.raises(ValueError, match="global_contract_revision_or_coverage_changed"):
            validate_contract(contract, "s" * 64, 2)


class TestDependencies:
    def test_no_dependencies(self) -> None:
        parts = [_make_part(0)]
        contract = {
            "status": "verified",
            "required_parts": [],
            "blocked_parts": [],
            "obligations": [],
            "schema": "global-contract-v2",
            "source_sha256": "s" * 64,
            "covered_parts": [0],
            "review_policy": "a",
            "sha256": "f" * 64,
        }
        deps = dependencies(parts, contract, 0)
        assert deps == []


class TestReadiness:
    def test_verified_contract_all_ready(self) -> None:
        parts = [_make_part(0)]
        contract = {
            "status": "verified",
            "required_parts": [],
            "blocked_parts": [],
            "obligations": [],
            "schema": "global-contract-v2",
            "source_sha256": "s" * 64,
            "covered_parts": [0],
            "review_policy": "a",
            "sha256": "f" * 64,
        }
        ready, reasons = readiness(parts, contract, {0})
        assert 0 in ready
        assert len(reasons) == 0

    def test_pending_contract_blocks_all(self) -> None:
        parts = [_make_part(0)]
        contract = {"status": "pending", "required_parts": [], "blocked_parts": [], "obligations": [], "covered_parts": []}
        ready, reasons = readiness(parts, contract, {0})
        assert len(ready) == 0
        assert 0 in reasons
