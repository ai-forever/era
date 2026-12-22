"""Source identities are explicit. A narrative prerequisite has no identity semantics."""

from unittest.mock import patch

import pytest

from era.core.situation_scope import conflicting_source_id
from era.core.situation_schema import SituationEncodingError
from era.experience import memory_situation as situation, beacon
from .test_method_review import _answer, _pair


@pytest.mark.parametrize(
    "kind,other,requested",
    [
        ("file", "report.csv", "summary.csv"),
        ("table", "orders", "customers"),
        ("database", "sales db", "hr db"),
        ("dataset", "q3 sales", "q4 sales"),
        ("dataset", "atlas", "Atlas"),
        ("лаборатория", "Альфа", "Бета"),
    ],
)
def test_named_source_is_exact_and_membership_allows_alternatives(kind, other, requested):
    sources = [(kind, requested, {"fragment_id": "f"})]
    cond = {"fact": f"source.{kind}.id", "op": "eq", "value": other}
    assert conflicting_source_id(cond, sources)
    assert conflicting_source_id({**cond, "value": requested}, sources) is None
    assert conflicting_source_id({**cond, "op": "in", "value": [other, requested]}, sources) is None
    assert conflicting_source_id({**cond, "op": "in", "value": [other]}, sources)


@pytest.mark.parametrize(
    "text",
    [
        "file summary.csv available",
        "stand a create_order is accessible",
        "stand a signing secret must be available",
        "table orders or customers available",
        "file one two three four five available",
        "order amount, currency, customer and order_id are available",
        "database sales db required",
        "file other.csv available",
    ],
)
def test_plain_prose_never_substitutes_for_source_id(text):
    assert conflicting_source_id({"fact": text, "op": "eq", "value": True}, [("file", "summary.csv", {})]) is None


def test_source_name_preserves_literal_case_and_independent_anchor():
    text = "Обработайте Atlas из обязательного набора."
    a = _answer(text)
    a["requested_sources"] = [dict(fragment_id=a["action_fragment_id"], kind="dataset", name="Atlas")]
    with patch.object(situation, "_source_exclusions", return_value=({}, [])) as check:
        result = _pair(text, a, a)
        assert check.call_args.args[0][0][:2] == ("dataset", "Atlas")
        assert beacon.normalize_situation(result) == result
    a["requested_sources"][0]["name"] = "atlas"
    with pytest.raises(SituationEncodingError):
        _pair(text, a, a)
