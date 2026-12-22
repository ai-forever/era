"""Terminal queries across compact pages, semantic evidence and response limits."""

import hashlib
import json
import time
from itertools import product
from pathlib import Path
from unittest.mock import Mock

import pytest

from era.core.card_contract import canonical_json
from era.hosts.query_fa import QueryFABackend, _inventory_page
from era.retrieval.query_response import build_response, _fit_response
from era.retrieval.query_selection import select_query, estimate_tokens
from . import test_core


def _card(i: int, body: str) -> dict:
    card = test_core._make_reviewed_card(f"card-{i:04d}")
    card.update(title=f"Version history {i}", body=body)
    card["query_contract"]["conditions"] = []
    return card


def _publish(tmp_path: Path, cards: list[dict]) -> Path:
    make = test_core.TestValidateQueryCatalog()._make_catalog
    now = time.time()
    for c in cards:
        store = make(c, now)
    store.update(
        cards=cards,
        eligible_versions={c["id"]: 2 for c in cards},
        source_eligible_versions={c["id"]: 1 for c in cards},
        counts={"source": len(cards), "admitted_new_versions": len(cards), "held_for_review": 0},
    )
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    return path


def _selection(card: dict, question: str, quote: str) -> dict:
    return {
        "version": card["version"],
        "body_sha256": hashlib.sha256(card["body"].encode()).hexdigest(),
        "coverage": [question],
        "body_quote": quote,
        "reason": "Applies to the current request.",
    }


@pytest.mark.parametrize("index", [0, 59, 119])
def test_both_roles_can_reach_any_page_and_read_before_selecting(tmp_path: Path, index: int) -> None:
    cards = [_card(i, "Read the release history.") for i in range(120)]
    target = cards[index]
    question = "How should we roll out this revision?"
    answer = "Confirm the final build and deploy it."
    target.update(title="Installation procedure", body=answer)
    path = _publish(tmp_path, cards)
    events = {"era_query_fa": [], "era_query_verifier": []}

    def invoke(request: dict, *, purpose: str, deadline: float) -> dict:
        data = json.loads(request["messages"][-1]["content"])
        page = data.get("tool_observation") or data["inventory_page"]
        events[purpose].append(page)
        if page.get("action") == "read":
            (c,) = page["cards"]
            assert c["body"] == answer and "conditions" in c and c["id"] == target["id"]
            selection = _selection(c, question, answer)
            assert c["body_sha256"] == selection["body_sha256"]
            return {"action": "select", "selections": [{"id": c["id"], **selection}]}
        assert len(canonical_json(page["cards"]).encode()) <= 8192
        for c in page["cards"]:
            assert "body" not in c
            if c["title"] == "Installation procedure":
                return {"action": "read", "ids": [c["id"]]}
        assert page["next_offset"] is not None
        return {"action": "browse", "limit": 100, "offset": page["next_offset"]}

    result = QueryFABackend(path, completion=invoke).select(question=question, selection_context={"query_id": "q", "deadline": time.time() + 60})
    assert result["status"] == "ready" and [c["id"] for c in result["materials"]] == [target["id"]]
    assert events["era_query_fa"] == events["era_query_verifier"]
    assert result["retrieval_counts"]["addressing_model_requests"] <= 12
    assert result["retrieval_counts"]["card_read_count"] == 2
    pages = events["era_query_fa"][:-1]
    ids = [row["id"] for page in pages for row in page["cards"]]
    assert ids == [c["id"] for c in cards[: len(ids)]]
    if index == 119:
        assert len(ids) == len(cards)


def test_large_metadata_does_not_hide_the_next_id() -> None:
    rows = [dict(id=str(n), version=1, title="例" * 4000, address={}, body_sha256="a" * 64) for n in range(4)]
    p = _inventory_page(rows, 1, 3)
    assert p["next_offset"] == 3 and [c["id"] for c in p["cards"]] == ["1", "2"]
    assert all(c["metadata_available_via_read"] for c in p["cards"])
    assert len(canonical_json(p["cards"]).encode()) <= 8192


@pytest.mark.parametrize(
    "q,body,claim,support,allow",
    [
        ("Calculate the airfare?", "Refresh the spreadsheet.", "?", ".", False),
        ("Calculate the airfare?", "Refresh the spreadsheet.", "airfare", ".", False),
        ("Calculate the airfare?", "Refresh the spreadsheet.", "?", "Refresh", False),
        ("Выпустить сборку.", "Проверьте сборку.", "у.", "у.", False),
        ("Use the value ℹ️", "Use the value ℹ️", "value", "\ufe0f", False),
        ("Inspect ID 7.", "Use 7 for the next field.", "7", "7", True),
        ("Find X.", "Label X is required.", "X", "X", True),
        ("查询 号", "使用 号", "号", "号", True),
        ("Explain «?»", "Use «?» for a question.", "?", "?", True),
        ("Explain «?»", "Use «?» for a question.", "Explain «?»", "?", True),
        ("Explain «?»", "Use «?» for a question.", "?", "Use «?» for a question.", True),
        ("Explain «?»", "Use «.» for a statement.", "«?»", "«.»", False),
        ("Explain «?»", "Is this a question?", "?", "?", False),
    ],
)
def test_semantic_citations_distinguish_symbols_and_short_ids(q: str, body: str, claim: str, support: str, allow: bool) -> None:
    card = _card(1, body)
    reading = {card["id"]: _selection(card, claim, support)}
    result = select_query([card], q, semantic_selection=(reading, reading))
    if allow:
        assert result["status"] == "ready" and len(result["materials"]) == 1
    else:
        assert result["status"] == "abstain" and result["outcome"] == "insufficient_semantic_evidence"
        assert not result["materials"] and not result["delivery_bundles"]


@pytest.mark.parametrize("flags", list(product([False, True], repeat=2)))
def test_implicit_and_explicit_resolved_addresses_share_coverage(flags: tuple[bool, bool]) -> None:
    cards = [_card(i, "Install the app.") for i in range(2)]
    address = cards[0]["beacon"]["address"].copy()
    for c, explicit in zip(cards, flags, strict=True):
        if explicit:
            c["beacon"]["address"]["state"] = "resolved"
    implicit = select_query(cards, "How to install?", address=address)
    explicit_result = select_query(cards, "How to install?", address={**address, "state": "resolved"})
    assert len(implicit["materials"]) == len(implicit["coverage"]) == 1
    assert implicit["coverage"] == explicit_result["coverage"]
    for state in ("ambiguous", "unresolved"):
        assert not select_query(cards, "How to install?", address={**address, "state": state})["materials"]


@pytest.mark.parametrize("rounds,limit,disagree", list(product([0, 2], [None, 16384], [False, True])))
def test_last_clarification_is_not_a_size_error(tmp_path: Path, rounds: int, limit: int | None, disagree: bool) -> None:
    deadline = time.time() + 60
    path = _publish(tmp_path, [_card(1, "Install the app.")])
    clarify = {"action": "clarify", "questions": [{"prompt": "Which app?", "options": []}]}
    actions = [clarify, {"action": "abstain", "reason": "No applicable card."} if disagree else clarify]
    result = QueryFABackend(path, completion=Mock(side_effect=actions)).select(question="Install?", selection_context={"query_id": "q", "deadline": deadline})
    request = dict(
        session_id="s",
        task_key="k",
        request_id="r",
        question="Install?",
        context_revision=0,
        deadline=deadline,
        parent_query_id=None,
        worker_claims={},
        protocol_version="era-query-v2",
        host_observation_refs=[],
        response_budget=None,
    )
    task = dict(task_id="task", intent_sha256="a" * 64, environment_revision="env", evidence={}, limits={"max_clarification_rounds": rounds})
    prepared = dict(
        request=request,
        request_digest="b" * 64,
        query_id="q",
        rounds=rounds,
        root_query_id=None,
        now=time.time(),
        limit=limit,
        bounded=bool(limit),
        context={"evidence_refs": []},
    )
    response = build_response("ns", task, prepared, result, external=True).response
    assert response["status"] == "abstain"
    assert response["outcome"] == ("independent_readings_disagree" if disagree else "semantic_intent_ambiguous")
    assert response["clarification_limit_reached"] and not response["clarifications"]
    assert not response["materials"] and "bundle_omission" not in response["selection_diagnostics"]
    assert response["response_size"]["charged_tokens"] == estimate_tokens(response)


def test_actual_size_overflow_still_reports_budget_exhaustion() -> None:
    response = dict(clarifications=[{"prompt": "X" * 6000}], status="needs_clarification", clarification_limit_reached=False, selection_diagnostics={})
    assert _fit_response(response, 1000) <= 1000
    assert response["status"] == "abstain" and response["outcome"] == "budget_exhausted"
    assert response["selection_diagnostics"]["bundle_omission"]["counts"]["clarifications"] == 1
