"""Offline paired search against an admitted catalog and the task-bound model runtime."""

import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

from era.hosts.query_fa import QueryFABackend, QueryFAError
from era.models.model_runtime import TaskCompletion
from era.retrieval.query_response import build_response
from era.retrieval.query_selection import select_query
from . import test_core


QUESTION = "Do not deploy the old release. 发布新版本。"
TARGET = "发布新版本。"
BODY = "Deploy the approved release."
READ = {"action": "read", "ids": ["card-1"]}


@pytest.fixture
def inventory(tmp_path: Path) -> tuple[Path, dict]:
    """A reviewed hint mentions the obsolete release, while the actual procedure supports the new one."""
    card = test_core._make_reviewed_card()
    card["body"] = BODY
    card["query_contract"]["relevance"]["coverage_terms"] = {"release": ["deploy the old release"]}
    card["query_contract"]["conditions"] = [
        {"id": "verified", "category": "dynamic_state", "fact": "verified", "op": "eq", "value": True, "check": "Check the approved release."}
    ]
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(test_core.TestValidateQueryCatalog()._make_catalog(card, time.time())), encoding="utf-8")
    return path, card


def _selection(**changes: object) -> dict:
    row = {
        "id": "card-1",
        "version": 2,
        "body_sha256": hashlib.sha256(BODY.encode()).hexdigest(),
        "coverage": [TARGET],
        "body_quote": BODY,
        "reason": "Matches the requested new release.",
        **changes,
    }
    return {"action": "select", "selections": [row]}


def _query(path: Path, completion: Callable, *, turns: int = 12, facts: dict | None = None) -> dict:
    backend = QueryFABackend(path, completion=completion, max_turns=turns)
    return backend.select(question=QUESTION, facts=facts, selection_context={"query_id": "job", "deadline": time.time() + 60})


@pytest.mark.parametrize("override", [False, True])
def test_roles_share_one_budget_and_no_answers(inventory: tuple[Path, dict], tmp_path: Path, override: bool) -> None:
    """Check role routing, history isolation and physical call receipts at the transport boundary."""
    path, _ = inventory
    roles = {"fa": {"model": "reader", "reasoning_effort": "low"}, "worker": {"model": "never-search"}}
    if override:
        roles["verifier"] = {"model": "checker", "reasoning_effort": "high"}
    calls = []
    actions = iter([READ, _selection(reason="private FA explanation"), READ, _selection()])

    def complete(payload: dict, **_: object) -> dict:
        calls.append(payload)
        return {
            "choices": [{"message": {"role": "assistant", "content": json.dumps(next(actions))}, "finish_reason": "stop"}],
            "_era_transport": {"status": "completed", "model": payload["model"], "backend": "openai-compatible", "physical_attempts": 1},
        }

    runtime = TaskCompletion(
        {
            "role_models": roles,
            "fa_model": "reader",
            "model_backend": "openai-compatible",
            "context_tokens": 32000,
            "max_output_tokens": 2048,
            "runtime_root": str(tmp_path),
        },
        operation_id="job",
        deadline=time.time() + 60,
        is_active=lambda: True,
        transport=Mock(complete=complete),
    )
    result = _query(path, runtime, turns=4, facts={"verified": True})
    assert result["status"] == "ready" and [item["id"] for item in result["materials"]] == ["card-1"]
    assert result["coverage"] == [TARGET]
    assert calls[0]["messages"][1:] == calls[2]["messages"][1:]
    assert len(calls[2]["messages"]) == 2 and "independent" in calls[2]["messages"][0]["content"]
    assert "private FA explanation" not in json.dumps(calls[2:])
    assert [r["purpose"] for r in runtime.records] == ["era_query_fa"] * 2 + ["era_query_verifier"] * 2
    assert [r["model"] for r in runtime.records] == ["reader"] * 2 + ["checker" if override else "reader"] * 2
    assert [r["reasoning_effort"] for r in calls] == ["low"] * 2 + ["high" if override else "low"] * 2
    assert len({r["request_id"] for r in runtime.records}) == 4
    counts = result["retrieval_counts"]
    assert counts["fa_reasoning_turns"] == counts["verifier_reasoning_turns"] == 2
    assert counts["addressing_model_requests"] == counts["provider_attempts"] == counts["provider_dispatches"] == 4
    assert counts["card_read_count"] == 2 and counts["unique_cards_read"] == 1


@pytest.mark.parametrize("decision", [_selection(coverage=["Do not deploy the old release."]), {"action": "abstain", "reason": "Different intent."}])
def test_disagreement_withholds_material_and_reaches_the_worker(inventory: tuple[Path, dict], decision: dict) -> None:
    """A conflicting selection must not be reintroduced by the response packer."""
    path, _ = inventory
    result = _query(path, Mock(side_effect=[READ, _selection(), READ, decision]), facts={"verified": True})
    assert not result["materials"] and not result["delivery_bundles"] and not result["candidate_materials"]
    deadline = time.time() + 30
    request = {
        "session_id": "s",
        "task_key": "k",
        "request_id": "r",
        "question": QUESTION,
        "context_revision": 0,
        "deadline": deadline,
        "parent_query_id": None,
        "worker_claims": {},
        "protocol_version": "era-query-v2",
        "host_observation_refs": [],
        "response_budget": None,
    }
    task = {"task_id": "task", "intent_sha256": "a" * 64, "environment_revision": "e", "evidence": {}, "limits": {"max_clarification_rounds": 2}}
    prepared = {
        "request": request,
        "request_digest": "b" * 64,
        "query_id": "job",
        "rounds": 0,
        "root_query_id": None,
        "now": time.time(),
        "limit": None,
        "bounded": False,
        "context": {"evidence_refs": []},
    }
    response = build_response("namespace", task, prepared, result, external=True).response
    assert response["status"] == "needs_clarification" and response["outcome"] == "independent_readings_disagree"
    assert response["clarifications"] and not response["material_manifest"] and "fa_trace" not in response


@pytest.mark.parametrize(
    "verifier,code",
    [
        ([_selection()], "prior_body_read"),
        ([READ, _selection(body_quote="Invented.")], "missing_or_ambiguous_semantic_quote"),
        ([READ, _selection(coverage=["发布新版本!"])], "missing_or_ambiguous_semantic_quote"),
        ([READ, _selection(body_sha256="a" * 64)], "wrong_body_hash"),
        ([READ, _selection(version=True)], "wrong_version"),
        ([READ, _selection(facts={"verified": True})], "invalid_fa_action_fields"),
        ([RuntimeError("unavailable")], "provider_failure"),
    ],
)
def test_each_reader_needs_its_own_valid_evidence(inventory: tuple[Path, dict], verifier: list, code: str) -> None:
    """Invalid or missing verifier evidence fails without a provider retry or local fallback."""
    path, _ = inventory
    completion = Mock(side_effect=[READ, _selection(), *verifier])
    with pytest.raises(QueryFAError, match=code) as failure:
        _query(path, completion, facts={"verified": True})
    assert completion.call_count == len(verifier) + 2
    assert failure.value.fa_trace["turns"][-1]["role"] == "verifier"


@pytest.mark.parametrize("facts,status", [({}, "conditional"), ({"verified": 1}, "abstain"), ({"verified": False}, "abstain")])
def test_agreement_never_supplies_a_host_fact(inventory: tuple[Path, dict], facts: dict, status: str) -> None:
    """A verified relevance choice still requires a typed observation."""
    path, _ = inventory
    result = _query(path, Mock(side_effect=[READ, _selection(), READ, _selection()]), facts=facts)
    assert result["status"] == status
    if status == "conditional":
        assert result["materials"][0]["diagnostic_only"] and result["missing_facts"] == ["verified"]
    else:
        assert not result["materials"]


def test_no_single_reading_or_fallback_even_with_a_full_exact_address(inventory: tuple[Path, dict]) -> None:
    """Structured lookup works in local mode only, without overriding semantic abstention."""
    path, card = inventory
    row = _selection()["selections"][0]
    reading = {row.pop("id"): row}
    with pytest.raises(ValueError, match="two_semantic_readings_required"):
        select_query([card], QUESTION, semantic_selection=reading)
    with pytest.raises(ValueError, match="missing_or_ambiguous_semantic_quote"):
        select_query([card], QUESTION + TARGET, semantic_selection=(reading, reading))
    address = card["beacon"]["address"]
    for rejected in (None, {**address, "state": "unresolved"}, {**address, "constraints": ["extra"]}):
        assert not select_query([card], QUESTION, facts={"verified": True}, address=rejected)["materials"]
    assert select_query([card], QUESTION, address=address, facts={"verified": True})["status"] == "ready"
    assert not select_query([card], QUESTION, address=address, facts={"verified": True}, semantic_selection=({}, {}))["materials"]
    completion = Mock()
    with pytest.raises(QueryFAError, match="insufficient_independent_reading_budget"):
        _query(path, completion, turns=1)
    empty = _query(path.with_name("absent.json"), completion)
    assert empty["outcome"] == "no_knowledge" and empty["retrieval_counts"]["addressing_model_requests"] == 0
    completion.assert_not_called()


def test_an_empty_literal_search_never_filters_an_independent_selection(inventory: tuple[Path, dict]) -> None:
    """The optional find tool cannot narrow the catalog or affect the verifier's initial context."""
    path, _ = inventory
    no_match = {"action": "search", "query": "Deploy … release", "offset": 0, "limit": 1}
    completion = Mock(side_effect=[no_match, READ, _selection(), READ, _selection()])
    result = _query(path, completion, turns=6, facts={"verified": True})
    requests = [call.args[0] for call in completion.call_args_list]
    assert json.loads(requests[1]["messages"][-1]["content"])["tool_observation"]["total"] == 0
    assert requests[0]["messages"] == requests[3]["messages"]
    assert result["status"] == "ready" and result["retrieval_counts"]["search_calls"] == 1


@pytest.mark.parametrize("changes", [{"rights_valid": False}, {"relation_blocked": True}, {"dependencies": [{"artifact_id": "missing", "version": 1}]}])
def test_joint_support_respects_admission_and_relations(inventory: tuple[Path, dict], changes: dict) -> None:
    """Two genuine quote matches cannot grant access or supply an absent dependency."""
    _, card = inventory
    row = _selection()["selections"][0]
    reading = {row.pop("id"): row}
    verifier = {"card-1": {**row, "reason": "Independent assessment."}}
    result = select_query([{**card, **changes}], QUESTION, facts={"verified": True}, semantic_selection=(reading, verifier))
    assert not result["materials"] and result["status"] == "abstain"
