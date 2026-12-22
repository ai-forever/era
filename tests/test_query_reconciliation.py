"""Bounded evidence review respects admission, context limits and source integrity."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from era.core.card_contract import digest
from era.hosts.query_fa import QueryFABackend, QueryFAError
from era.retrieval.query_reconciliation import reconciliation_candidate
from era.retrieval.query_selection import select_query

from .test_query_verification import _card, _publish, _selection

GOAL = "Verify the current revision."
CONTEXT = "We are distributing a new document."
QUESTION = CONTEXT + " " + GOAL
FIRST = "Check the document identifier."
LAST = "Compare its revision with the registry."
BODY = FIRST + "\n" + LAST


def _case(tmp_path: Path, *, gate: bool = False) -> tuple[Path, list[dict]]:
    items = [_card(1, BODY), _card(2, "Inventory of labels.")]
    if gate:
        items[0]["query_contract"]["conditions"] = [
            {"id": "ready", "category": "dynamic_state", "fact": "ready", "op": "eq", "value": True, "check": "Check status."}
        ]
    return _publish(tmp_path, items), items


def _reader(cards: list[dict], fault: str = "", observer=None):
    calls: list[dict] = []

    def answer(request: dict, *, purpose: str, deadline: float) -> dict:
        calls.append(request)
        payload = json.loads(request["messages"][-1]["content"])
        first = purpose == "era_query_fa"
        if "proposal_sha256" in payload:
            assert len(request["messages"]) == 1
            assert "private explanation" not in request["messages"][0]["content"]
            assert payload["proposal_sha256"] == digest(payload["payload"])
            assert payload["payload"]["request"]["question"] == QUESTION
            if observer:
                observer(first)
            vote = {"action": "confirm", "proposal_sha256": payload["proposal_sha256"], "confirmed_ids": [cards[0]["id"]]}
            if not first:
                if fault == "digest":
                    vote["proposal_sha256"] = "0" * 64
                if fault == "duplicate":
                    vote["confirmed_ids"] *= 2
                if fault == "extra":
                    vote["other"] = True
                if fault == "withhold":
                    vote.update(action="withhold", confirmed_ids=[])
                if fault == "provider":
                    raise RuntimeError("model unavailable")
            return vote
        if "tool_observation" not in payload:
            return {"action": "read", "ids": [cards[0]["id"]] if first and fault == "unread" else [c["id"] for c in cards]}
        row = _selection(cards[0], GOAL, FIRST if first or fault == "exact" else LAST)
        row["reason"] = "private explanation " + str(first)
        if first and fault != "exact":
            row["coverage"].append(CONTEXT)
        if first and fault == "disjoint":
            row["coverage"] = [CONTEXT]
        records = [dict(id=cards[0]["id"], **row)]
        if not first and fault in {"subset", "unread"}:
            records.append(dict(id=cards[1]["id"], **_selection(cards[1], GOAL, cards[1]["body"])))
        return {"action": "select", "selections": records}

    return answer, calls


def _run(backend: QueryFABackend, facts=None) -> dict:
    return backend.select(question=QUESTION, facts=facts, selection_context={"query_id": "job", "deadline": time.time() + 60})


@pytest.mark.parametrize("kind", ["", "subset"])
def test_two_fresh_confirmations_bind_a_narrower_scope_and_wider_passage(tmp_path: Path, kind: str) -> None:
    path, cards = _case(tmp_path)
    fn, calls = _reader(cards, kind)
    r = _run(QueryFABackend(path, completion=fn, max_turns=6))
    assert r["status"] == "ready" and [c["body"] for c in r["materials"]] == [BODY]
    assert r["coverage"] == [GOAL]
    assert r["materials"][0]["relevance"]["subquery_evidence"]["body"]["quote"] == BODY
    assert len({c["turn"] for c in calls}) == len(calls) == r["retrieval_counts"]["addressing_model_requests"] == 6
    assert calls[-1]["messages"] == calls[-2]["messages"] and calls[-1]["system"] != calls[-2]["system"]
    trace = r["fa_trace"]
    assert trace["evidence_review"]["status"] == "confirmed"
    assert trace["evidence_review"]["omitted_ids"] == ([cards[1]["id"]] if kind else [])
    assert trace["readings"]["fa"]["selections"][0]["body_quote"] == FIRST
    assert trace["readings"]["verifier"]["selections"][0]["body_quote"] == LAST
    assert trace["decision"]["selections"][0]["body_quote"] == BODY


@pytest.mark.parametrize("fault", ["digest", "duplicate", "extra", "withhold", "disjoint", "unread", "disabled", "budget", "context"])
def test_no_implicit_or_one_sided_approval(tmp_path: Path, fault: str) -> None:
    path, cards = _case(tmp_path)
    fn, calls = _reader(cards, fault)

    def fits(request, purpose):
        return not (fault == "context" and purpose == "era_query_verifier" and "proposal_sha256" in request["messages"][0]["content"])

    backend = QueryFABackend(path, completion=fn, fits_request=fits, max_turns=5 if fault == "budget" else 6, reconcile_evidence=fault != "disabled")
    r = _run(backend)
    assert r["outcome"] == "independent_readings_disagree"
    assert not r["materials"] and not r["candidate_materials"] and not r["delivery_bundles"]
    assert len(calls) == (6 if fault in {"digest", "duplicate", "extra", "withhold"} else 4)


def test_exact_pair_has_no_extra_dispatch(tmp_path: Path) -> None:
    path, cards = _case(tmp_path)
    fn, calls = _reader(cards, "exact")
    r = _run(QueryFABackend(path, completion=fn))
    assert r["status"] == "ready" and "evidence_review" not in r["fa_trace"] and len(calls) == 4


@pytest.mark.parametrize("facts", [{}, {"ready": False}, {"ready": True}])
def test_review_does_not_invent_an_environment_fact(tmp_path: Path, facts: dict) -> None:
    path, cards = _case(tmp_path, gate=True)
    fn, _ = _reader(cards)
    r = _run(QueryFABackend(path, completion=fn), facts)
    assert r["fa_trace"]["evidence_review"]["status"] == "confirmed"
    delivered = [m for m in r["materials"] if not m["diagnostic_only"] and m["applicability"] == "TRUE"]
    assert bool(delivered) == bool(facts.get("ready"))


def test_catalog_is_revalidated_between_both_confirmations(tmp_path: Path) -> None:
    path, cards = _case(tmp_path)

    def change(first):
        if first:
            old = json.loads(path.read_text(encoding="utf-8"))
            old["revision"] = "other"
            path.write_text(json.dumps(old), encoding="utf-8")

    fn, calls = _reader(cards, observer=change)
    with pytest.raises(QueryFAError, match="fa_catalog_changed_during_selection"):
        _run(QueryFABackend(path, completion=fn))
    assert len(calls) == 5


def test_provider_failure_has_no_fallback(tmp_path: Path) -> None:
    path, cards = _case(tmp_path)
    fn, calls = _reader(cards, "provider")
    with pytest.raises(QueryFAError, match="fa_provider_failure"):
        _run(QueryFABackend(path, completion=fn))
    assert len(calls) == 6


@pytest.mark.parametrize("reason", ["linked", "conflict", "disjoint", "long", "crossed"])
def test_no_proposal_for_unsafe_slices(reason: str) -> None:
    base = _card(1, FIRST + (" " * 2010 if reason == "long" else " ") + LAST)
    other, third = _card(2, FIRST), _card(3, LAST)
    left = {base["id"]: _selection(base, GOAL, FIRST)}
    right = {base["id"]: _selection(base, CONTEXT if reason == "disjoint" else GOAL, LAST)}
    if reason == "linked":
        base["dependencies"] = [{"artifact_id": other["id"], "version": other["version"]}]
    if reason == "conflict":
        base["conflicts"] = [other["id"]]
    if reason == "crossed":
        left[other["id"]] = _selection(other, GOAL, FIRST)
        right[third["id"]] = _selection(third, GOAL, LAST)
    cards = [base, other, third]
    assert reconciliation_candidate(cards, QUESTION, (left, right)) is None
    strict = select_query(cards, QUESTION, semantic_selection=(left, right))
    assert strict["outcome"] == "independent_readings_disagree" and not strict["materials"]
