"""Order, scope and lifecycle of a single typed assertion graph."""

from __future__ import annotations

from copy import deepcopy
from itertools import permutations

import pytest

from era.core.assertion_state import resolve_claims

_KEY = ("b1", "batch.serial")


def _row(uid: str, value: str = "0042", *refs: str, **fields: object) -> dict:
    return {"id": uid, "entity": "b1", "field": "batch.serial", "value": value, "mode": "asserted", "time": "current", "replaces": list(refs), **fields}


def _state(rows: list[dict], reason: str, ids: list[str], value: str | None = None) -> None:
    result = {"state": "unknown" if value is None else "known", "value": value, "reason": reason, "claims": ids}
    for order in permutations(rows):
        assert resolve_claims(list(order)) == {_KEY: result}


def test_distinct_owners_and_attributes_with_equal_identifiers() -> None:
    assert resolve_claims([]) == {}
    rows = [
        _row("a"),
        _row("b", "cancelled", field="batch.status"),
        _row("c", "42", entity="b2"),
        _row("d", "active", entity="b2", field="batch.status"),
        _row("e", entity="i1", field="invoice.number"),
        _row("f", "valid", entity="i1", field="invoice.status"),
        _row("g", entity="i1", field="invoice.serial"),
        _row("h", entity="m1", field="machine.serial"),
    ]
    before = deepcopy(rows)
    result = resolve_claims(rows)
    assert rows == before
    assert list(result) == sorted(result)
    assert len(result) == len(rows)
    for row in rows:
        assert result[row["entity"], row["field"]] == {"state": "known", "value": row["value"], "reason": "confirmed", "claims": [row["id"]]}


def test_conflicting_branches_require_explicit_correction() -> None:
    a = _row("a")
    b = _row("b", "42", "a")
    c = _row("c", "9007199254740993", "a")
    _state([a, b, c], "conflict", ["b", "c"])
    _state([a, b, c, _row("d", "9007199254740992", "b", "c")], "confirmed", ["d"], "9007199254740992")
    _state([a, b, c, _row("d", "42", "b", mode="revoked")], "confirmed", ["c"], "9007199254740993")
    _state([_row("x", "42"), _row("y", "0042")], "conflict", ["x", "y"])
    _state([_row("x"), _row("y")], "confirmed", ["x", "y"], "0042")


def test_withdrawal_and_new_assignment_do_not_restore_old_value() -> None:
    history = [_row("old"), _row("new", "55", "old"), _row("withdraw", "55", "new", mode="revoked")]
    _state(history, "revoked", ["withdraw"])
    _state(history + [_row("again", "55", "withdraw")], "confirmed", ["again"], "55")
    _state(history + [_row("again", "55", "withdraw", time="past")], "not_current", ["again"])
    _state([_row("old"), _row("expired", "55", "old", time="past")], "not_current", ["expired"])


@pytest.mark.parametrize("negative", ["revoked", "negated"])
def test_a_denial_cannot_grant_the_opposite(negative: str) -> None:
    denied = _row("n", mode=negative)
    _state([denied], negative, ["n"])
    _state([_row("a"), denied], "conflict", ["a", "n"])
    _state([_row("a", "42"), denied], "confirmed", ["a"], "42")


@pytest.mark.parametrize("fields", [{"time": "future"}, {"mode": "hypothetical"}, {"mode": "revoked", "time": "future"}])
def test_plan_and_hypothesis_have_no_effect_now(fields: dict) -> None:
    _state([_row("a"), _row("b", "0042", "a", **fields)], "confirmed", ["a"], "0042")
    reason = "hypothetical" if fields.get("mode") == "hypothetical" else "not_current"
    _state([_row("b", **fields)], reason, ["b"])


@pytest.mark.parametrize(
    "bad",
    [
        [_row("a"), _row("a")],
        [_row("a", replaces=["a"])],
        [_row("a", replaces=["b"]), _row("b", replaces=["a"], time="future")],
        [_row("a", replaces=["b"]), _row("b", replaces=["c"]), _row("c", replaces=["a"], mode="hypothetical")],
        [_row("a", replaces=["missing"])],
        [_row("a"), _row("b", replaces=["a", "a"])],
        [_row("a"), _row("b", replaces=["a"], entity="b2")],
        [_row("a"), _row("b", replaces=["a"], entity="i1", field="invoice.serial")],
        [_row("a"), _row("b", replaces=["a"], entity="m1", field="machine.serial")],
        [_row("a"), _row("b", "cancelled", "a", field="batch.status")],
        [_row("a"), _row("b", field="invoice.number")],
        [_row("a"), _row("b", "42", "a", mode="revoked")],
        [_row("")],
        [_row("a", " ")],
        [_row("a", field="party.serial")],
        [_row("a", entity="")],
        [_row("a", mode="granted")],
        [_row("a", time="tomorrow")],
        [_row("a", replaces="b")],
        [_row("a", replaces=[{}])],
        [_row("a", field=[])],
        [{**_row("a"), "value": 9007199254740993}],
        [{}],
    ],
)
def test_invalid_component_rejects_all_fields(bad: list[dict]) -> None:
    with pytest.raises(ValueError):
        resolve_claims([_row("first", entity="i1", field="invoice.number"), *bad])


def test_iterative_validation_of_long_chains() -> None:
    rows = [_row("0")] + [_row(str(n), str(n), str(n - 1)) for n in range(1, 1501)]
    assert resolve_claims(rows[::-1])[_KEY]["claims"] == ["1500"]
    rows[0]["replaces"] = ["1500"]
    with pytest.raises(ValueError, match="claim_cycle"):
        resolve_claims(rows)
