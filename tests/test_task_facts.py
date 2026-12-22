"""Facts about task parameters read from the trusted task text."""

from __future__ import annotations

import hashlib

import pytest

from era.core.situation_fragments import TaskFragments
from .compat_v2.task_facts import (
    TASK_FACT_SCHEMA,
    TaskFactError,
    missing_facts,
    normalize_conditions,
    supports,
    task_fact_response_format,
    verify_claims,
    verify_source,
)

TASK = (
    "Register an order on stand A through the stand module: order_id='ORD-7', amount 1250.50 RUB, customer='ivanov'.\n"
    "The signing secret of stand A is provided. Reply with the confirmation code."
)


def _fragments() -> TaskFragments:
    return TaskFragments(TASK, "scope")


def _fragment_with(text: str) -> str:
    return next(item["fragment_id"] for item in _fragments().items if text in item["text"])


def _answer(*claims: dict) -> dict:
    return {"schema": TASK_FACT_SCHEMA, "facts": list(claims)}


CONDITIONS = normalize_conditions(
    [
        {"fact": "order.stand", "op": "eq", "value": "Stand A"},
        {"fact": "order.amount", "op": "exists", "value": True},
        {"fact": "order.secret.available", "op": "eq", "value": True},
    ]
)


class TestSupports:
    @pytest.mark.parametrize(
        "value,quote,expected",
        [
            ("Stand A", "on stand A through", True),
            ("stand a", "on stand A through", True),
            ("A", "on stand A through", True),
            ("A", "a cat sat on a mat", False),
            ("1250.50", "amount 1250.50 RUB", True),
            ("1250", "amount 1250.50 RUB", False),
            ("RUB", "amount 1250.50 RUB", True),
            ("ord", "order_id='ORD-7'", False),
            (True, "The signing secret is provided.", True),
            (True, "   ", False),
            (False, "anything", False),
            (None, "anything", False),
            ("", "anything", False),
            (7, "page 7 of the report", True),
            (1250.5, "amount 1250.50 RUB", True),
            (1250.50, "amount 1250,50 RUB", True),
            (1250, "amount 1250.50 RUB", False),
            (1250.5, "amount 12501250.50 RUB", False),
            (3, "step 3.1 of 3-4", False),
            (7, "page 77 of the report", False),
        ],
    )
    def test_whole_literal_in_quote(self, value, quote, expected) -> None:
        assert supports(value, quote) is expected


class TestVerifyClaims:
    def test_stated_facts_are_accepted_with_their_source(self) -> None:
        fid = _fragment_with("stand module")
        accepted = verify_claims(
            _fragments(),
            CONDITIONS,
            _answer({"fact": "order.stand", "value": "Stand A", "fragment_id": fid}, {"fact": "order.amount", "value": "1250.50", "fragment_id": fid}),
        )
        assert [item["fact"] for item in accepted] == ["order.stand", "order.amount"]
        source = accepted[0]["source"]
        assert source["kind"] == "task_text" and source["task_sha256"] == hashlib.sha256(TASK.encode()).hexdigest()
        assert verify_source(TASK, source, "Stand A")

    def test_value_takes_the_form_the_card_requires(self) -> None:
        fid = _fragment_with("stand module")
        accepted = verify_claims(_fragments(), CONDITIONS, _answer({"fact": "order.stand", "value": "stand A", "fragment_id": fid}))
        assert accepted[0]["value"] == "Stand A"
        assert verify_source(TASK, accepted[0]["source"], accepted[0]["value"])

    def test_short_literal_keeps_its_case(self) -> None:
        conditions = normalize_conditions([{"fact": "order.stand", "op": "eq", "value": "A"}])
        fid = _fragment_with("stand module")
        assert verify_claims(_fragments(), conditions, _answer({"fact": "order.stand", "value": "a", "fragment_id": fid})) == []
        assert verify_claims(_fragments(), conditions, _answer({"fact": "order.stand", "value": "A", "fragment_id": fid}))[0]["value"] == "A"

    def test_unstated_value_is_dropped(self) -> None:
        fid = _fragment_with("stand module")
        assert verify_claims(_fragments(), CONDITIONS, _answer({"fact": "order.stand", "value": "Stand B", "fragment_id": fid})) == []

    def test_negative_and_unrequested_facts_are_dropped(self) -> None:
        fid = _fragment_with("stand module")
        out = _answer({"fact": "order.secret.available", "value": False, "fragment_id": fid}, {"fact": "other.fact", "value": "ORD-7", "fragment_id": fid})
        assert verify_claims(_fragments(), CONDITIONS, out) == []

    def test_invented_fragment_is_dropped(self) -> None:
        out = _answer({"fact": "order.stand", "value": "Stand A", "fragment_id": "f" + "0" * 24})
        assert verify_claims(_fragments(), CONDITIONS, out) == []

    def test_fragment_must_state_the_value(self) -> None:
        elsewhere = _fragment_with("signing secret")
        assert verify_claims(_fragments(), CONDITIONS, _answer({"fact": "order.amount", "value": "1250.50", "fragment_id": elsewhere})) == []

    def test_capability_needs_its_fragment(self) -> None:
        accepted = verify_claims(
            _fragments(), CONDITIONS, _answer({"fact": "order.secret.available", "value": True, "fragment_id": _fragment_with("signing secret")})
        )
        assert [item["fact"] for item in accepted] == ["order.secret.available"]

    @pytest.mark.parametrize(
        "out", [None, [], {}, {"schema": "x", "facts": []}, {"schema": TASK_FACT_SCHEMA, "facts": "no"}, {"schema": TASK_FACT_SCHEMA, "facts": [], "x": 1}]
    )
    def test_malformed_answer_raises(self, out) -> None:
        with pytest.raises(TaskFactError):
            verify_claims(_fragments(), CONDITIONS, out)


class TestVerifySource:
    def _source(self) -> dict:
        fid = _fragment_with("stand module")
        return verify_claims(_fragments(), CONDITIONS, _answer({"fact": "order.stand", "value": "Stand A", "fragment_id": fid}))[0]["source"]

    def test_changed_task_invalidates_the_proof(self) -> None:
        assert verify_source(TASK, self._source(), "Stand A")
        assert not verify_source(TASK.replace("stand A", "stand B"), self._source(), "Stand A")

    def test_other_value_is_not_covered_by_the_quote(self) -> None:
        assert not verify_source(TASK, self._source(), "Stand B")

    @pytest.mark.parametrize("change", [{"start": -1}, {"end": 10**9}, {"kind": "host"}, {"quote_sha256": "0" * 64}])
    def test_tampered_source_is_rejected(self, change) -> None:
        assert not verify_source(TASK, {**self._source(), **change}, "Stand A")

    def test_extra_or_missing_fields_are_rejected(self) -> None:
        source = self._source()
        assert not verify_source(TASK, {**source, "extra": 1}, "Stand A")
        assert not verify_source(TASK, {k: v for k, v in source.items() if k != "end"}, "Stand A")
        assert not verify_source(TASK, None, "Stand A")


class TestHelpers:
    def test_missing_facts_only_lists_unestablished_ones(self) -> None:
        trace = {
            "precondition_rejections": {
                "art_1": [{"fact": "a", "detail": "missing_fact"}, {"fact": "b", "detail": None, "state": "false"}, {"fact": "a", "detail": "missing_fact"}],
                "art_2": [{"fact": "c", "detail": None}],
            }
        }
        assert missing_facts(trace) == {"art_1": ["a"]}
        assert missing_facts({}) == {} and missing_facts(None) == {}

    def test_conditions_are_unique_and_validated(self) -> None:
        assert len(normalize_conditions([{"fact": "a", "op": "exists", "value": True}] * 3)) == 1
        with pytest.raises(TaskFactError):
            normalize_conditions([{"fact": " padded", "op": "eq", "value": 1}])
        with pytest.raises(TaskFactError):
            normalize_conditions([{"fact": "bad\x00name", "op": "eq", "value": 1}])
        with pytest.raises(TaskFactError):
            normalize_conditions("x")
        assert normalize_conditions([{"fact": "order registration target", "op": "eq", "value": "Stand A"}])[0]["fact"] == "order registration target"

    def test_response_format_is_strict_and_closed(self) -> None:
        schema = task_fact_response_format()["json_schema"]
        assert schema["strict"] is True and schema["schema"]["additionalProperties"] is False
        assert schema["schema"]["properties"]["facts"]["items"]["additionalProperties"] is False
