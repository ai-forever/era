"""Addressed selection and borrow revisions, with an in-memory storage boundary."""

import json
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from era.experience import beacon_slice, borrows, trajectory, weights
from era.foundation import config
from era.storage import database as db


def _card(key, *, goal="send", body="Send the file.", fmt=None, deps=(), coverage=()):
    contract = dict(
        schema="beacon-v1",
        address=dict(goal=goal, relation="dispatch", constraints=[]),
        pre=[] if fmt is None else [dict(fact="format", op="eq", value=fmt)],
        post=[dict(id="done", fact="done", op="eq", value=True)],
        coverage=list(coverage),
        dependencies=[dict(artifact_id=target, version=1) for target in deps],
    )
    return dict(
        id=key,
        version=1,
        title="Instruction",
        body=body,
        kind="skill",
        class_key="dispatch",
        env="",
        author_id="worker",
        status=config.ST_VERIFIED,
        retired=False,
        valid_from=None,
        valid_until=None,
        beacon_json=json.dumps(contract),
        pre_json="[]",
        preconditions="",
    )


@pytest.fixture
def inventory(monkeypatch):
    state = SimpleNamespace(cards={}, links=[], history=set(), relations=[])
    store = SimpleNamespace(
        graph_artifacts=lambda: deepcopy(state.cards),
        address_head=lambda: "",
        section_ids=set,
        lineage_ids=set,
        graph_links=lambda: deepcopy(state.links),
        verified_history=lambda agent: state.history.copy(),
        borrower_votes=list,
    )
    monkeypatch.setattr(db, "memory_rows", lambda: store)
    monkeypatch.setattr(db, "weight_records", lambda: SimpleNamespace(frozen_time=lambda: None))
    monkeypatch.setattr(db, "beacon_relations_records", lambda: SimpleNamespace(accepted=lambda: state.relations))
    monkeypatch.setattr(db, "owner_profile", lambda: SimpleNamespace(setting=lambda key: None))
    monkeypatch.setattr(db, "now", lambda: 1000)
    monkeypatch.setattr(db, "log", lambda *args: None)
    monkeypatch.setattr(db, "atomic", nullcontext)
    monkeypatch.setattr(weights, "author_score", lambda *args, **kwargs: 0.5)
    return state


def _choose(state, cards, *, budget=2, goal="send", query="", **situation):
    state.cards = {x["id"]: x for x in cards}
    trace = {}
    found = beacon_slice.slice_for(
        "dispatch",
        budget=budget,
        situation=dict(goal=goal, relation="dispatch", **situation),
        agent_id="other",
        query=query,
        trace=trace,
    )
    return [card["id"] for card in found], trace


def test_distinct_routes_precede_another_copy_of_first_action(inventory):
    cards = [_card("a"), _card("b", body="Another dispatch instruction"), _card("c", goal="print", body="Print " * 120)]
    extra = [dict(goal="print", relation="dispatch", constraints=[], source_quote="Print the file.")]
    ids, trace = _choose(inventory, cards, subquestions=extra)
    assert set(ids) == {"a", "c"}
    assert [entry["root"] for entry in trace["budget_omitted"]] == ["b"]
    assert not trace.get("missing_actions")


def test_shared_prerequisite_counted_once_and_closed_under_budget(inventory):
    cards = [
        _card("a", deps=["p"]),
        _card("b", goal="print", deps=["p"]),
        _card("p", goal="prepare"),
        _card("wrong", deps=["p", "other"]),
        _card("other", goal="check"),
    ]
    extra = [dict(goal="print", relation="dispatch", constraints=[], source_quote="Print the file.")]
    ids, _ = _choose(inventory, cards, subquestions=extra, budget=3)
    assert set(ids) == {"a", "b", "p"}
    ids, _ = _choose(inventory, cards, subquestions=extra, budget=1)
    assert ids == []


def test_feasible_alternative_preserves_required_coverage(inventory):
    cards = [
        _card("a", deps=["p"], coverage=["receipt"]),
        _card("p", goal="prepare"),
        _card("b", coverage=["receipt"], body="Create receipt " * 30),
        _card("c", coverage=["archive"]),
    ]
    ids, trace = _choose(inventory, cards, coverage=["receipt", "archive"])
    assert set(ids) == {"b", "c"}
    assert trace["missing_coverage"] == []


def test_known_false_is_not_unknown_or_conflicted(inventory):
    a, b = _card("a"), _card("b", fmt="csv")
    ids, trace = _choose(inventory, [a, b], facts={"format": "xlsx"})
    assert ids == ["a"] and trace["complete_for_known_graph"]
    assert trace["addressed_but_blocked"]["b"][0]["state"] == "false"
    assert trace["known_inapplicable_alternatives"] == ["b"]
    ids, trace = _choose(inventory, [a, b])
    assert ids == ["a"] and not trace["complete_for_known_graph"]
    assert trace["worker_guidance"]["conditional_previews"][0]["artifact_id"] == "b"
    ids, trace = _choose(inventory, [b], facts={"format": "xlsx"}, query="Send file")
    assert not ids and not trace["complete_for_known_graph"]
    inventory.links.append(dict(src="a", dst="b", rel="conflicts"))
    ids, trace = _choose(inventory, [a, b], facts={"format": "csv"})
    assert not ids and not trace["complete_for_known_graph"]


@pytest.mark.parametrize("strong,weak", [("a", "z"), ("z", "a")])
def test_lexical_fallback_keeps_relevance_independent_of_ids(inventory, strong, weak):
    cards = [_card(weak, body="invoice car"), _card(strong, body="invoice VAT")]
    for budget in (1, 2):
        ids, trace = _choose(inventory, cards, budget=budget, goal="unknown", query="invoice VAT")
        assert ids == [strong, weak][:budget]
        assert trace["resolution"]["state"] == "fallback"
    assert _choose(inventory, cards, goal="unknown", query="invoice VAT", allow_fallback=False)[0] == []


def test_borrow_refresh_freezes_rank_inputs_but_rechecks_restrictions(inventory, monkeypatch):
    cards = [_card("a"), _card("b"), _card("c", goal="archive")]
    situation = dict(goal="send", relation="dispatch")
    inventory.cards = {row["id"]: row for row in cards}
    records, contexts = Mock(), {}
    records.agent_environment.return_value = {"env": ""}
    records.active_artifacts.side_effect = lambda: list(inventory.cards.values())
    records.borrow.return_value = dict(closed_at=None, expires_at=2000, agent_id="other")
    records.expiration.return_value = dict(expires_at=2000)
    records.successor.return_value = None
    records.pin_context.side_effect = contexts.__setitem__
    records.load_context.side_effect = contexts.__getitem__
    monkeypatch.setattr(db, "borrow_records", lambda: records)
    monkeypatch.setattr(db, "operation_records", lambda: SimpleNamespace(is_frozen=lambda: False))
    monkeypatch.setattr(db, "practice_records", lambda: SimpleNamespace(borrower_counts=lambda *a, **k: {}))
    monkeypatch.setattr(db, "new_id", lambda kind: "borrow")
    monkeypatch.setattr(trajectory, "open_plan", lambda *a, **k: None)
    monkeypatch.setattr(borrows, "delivery_history", lambda bid: [])
    original = borrows.open_borrow("other", "dispatch", budget=1, protocol="addressed-v1", situation=situation)
    assert [x["id"] for x in original["artifacts"]] == ["a"]
    _, payload, sha, request, _ = records.save_delivery.call_args.args
    records.delivery.return_value = dict(payload_json=payload, payload_sha256=sha, request_json=request)
    records.artifact_ids.return_value = {"artifact_ids": records.open.call_args.args[3]}

    def refresh(key):
        receipt = borrows.refresh_delivery("borrow", situation=situation, operation_id=key, observation_receipt={})
        return [x["id"] for x in receipt["payload"]["artifacts"]]

    inventory.links.append(dict(src="b", dst="c", rel="co_borrow"))
    assert _choose(inventory, cards, budget=1)[0] == ["b"]
    assert refresh("fresh-link") == ["a"]
    inventory.history.add("c")
    assert refresh("fresh-history") == ["a"]
    inventory.links.append(dict(src="a", dst="b", rel="conflicts"))
    assert refresh("live-conflict") == []
    inventory.links.clear()
    inventory.cards["a"]["retired"] = True
    assert refresh("live-revocation") == ["b"]
