"""Verify the writer sees current confirmation, never private ledger entries."""

import json
import time

import pytest

from era.foundation.runtime_io import digest
from era.hosts import fact_context
from tests.test_fact_trust_calibration import _card


def _root(name, text=None):
    now = time.time()
    return dict(root_sha256=digest(name), observation_sha256=digest(text or name), observed_at=now - 20, valid_until=now + 120)


def _visible(monkeypatch, *cards):
    monkeypatch.setattr(fact_context, "collect", lambda *args, **kwargs: (cards, {}))
    peers = fact_context.visible_facts(None, "task", dict(borrow_id="active"), "Orion was in Berlin 2031.")
    assert all(
        set(p) == {"index", "pin", "subject", "value", "period", "polarity", "relation", "statement", "status", "same_source_is_not_independent"} for p in peers
    )
    assert all(p["index"] == n for n, p in enumerate(peers))
    assert digest("root1") not in json.dumps(peers)
    return [p["status"] for p in peers]


@pytest.mark.parametrize("reverse", [False, True])
def test_confirmation_is_resolved_across_competing_peers(monkeypatch, reverse):
    old = dict(_card("a"), origins=[_root("root1"), _root("root2")])
    new = dict(_card("b", value="Oslo"), origins=[_root("root3")])
    cards = [new, old] if reverse else [old, new]
    assert _visible(monkeypatch, *cards) == (["attributed", "confirmed"] if reverse else ["confirmed", "attributed"])
    new["origins"].append(_root("root4"))
    assert _visible(monkeypatch, *cards) == ["attributed", "attributed"]
    new["origins"] = [_root("root2", "conflicting")]
    assert _visible(monkeypatch, *cards) == ["attributed", "attributed"]


def test_separate_scope_and_authorized_projection(monkeypatch):
    earlier = dict(_card("a", period="2030"), origins=[_root("root1"), _root("root2")])
    later = dict(_card("b", value="Oslo"), origins=[_root("root3"), _root("root4")])
    unrelated = dict(_card("c", subject="Sirius"), origins=[_root("root5"), _root("root6")])
    assert _visible(monkeypatch, earlier, later, unrelated) == ["confirmed", "confirmed"]
    later["origins"][0]["valid_until"] = time.time() - 1
    assert _visible(monkeypatch, earlier, later, unrelated) == ["confirmed", "attributed"]
    earlier["origins"] = [dict(_root("root1"), copies=[_root("root2", "root1")])]
    assert _visible(monkeypatch, earlier, later, unrelated) == ["attributed", "attributed"]


def test_two_independent_citations_can_support_one_result(monkeypatch):
    first = dict(_card("a", report="Log A"), origins=[_root("root1")])
    second = dict(_card("b", report="Log B"), origins=[_root("root2")])
    ungrounded = dict(_card("c", report="Log C"), origins=[])
    assert _visible(monkeypatch, first, second, ungrounded) == ["confirmed", "confirmed", "attributed"]
