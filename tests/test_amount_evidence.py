"""Amount evidence must survive dishonest proposals and receipt replay."""

from __future__ import annotations

from decimal import localcontext
from hashlib import sha256

import pytest

from .compat_v2 import task_facts as tf
from era.core.situation_fragments import TaskFragments


def _claims(text: str, value: object, schema: str, index: int = 0, field: str = "amount") -> list[dict]:
    fragments = TaskFragments(text, "payment")
    item = fragments.items[index]
    claim = dict(fragment_id=item["fragment_id"], fact=field, value=value)
    if schema == tf.TYPED_FACT_SCHEMA:
        claim.update(role="amount", subject=item["text"].split()[0], mode="asserted", time="current", replaces_fragment_id=None)
    rows = tf.verify_claims(fragments, [{"fact": field}], {"schema": schema, "facts": [claim]})
    for row in rows:
        assert tf.verify_source(text, row["source"], value, field)
    return rows


@pytest.mark.parametrize("schema", [tf.TASK_FACT_SCHEMA, tf.TYPED_FACT_SCHEMA])
@pytest.mark.parametrize("gap", [" ", "\u00a0", "\u202f", "\u2009", "\t", "\n", "\r\n"])
@pytest.mark.parametrize("positive,negative", [("плюс", "минус"), ("plus", "minus"), ("+", "−"), ("＋", "－")])
def test_sign_is_preserved_in_both_fragments(schema: str, gap: str, positive: str, negative: str) -> None:
    for sign, value in [(positive, 83), (negative, -83)]:
        prefix = "Receipt 🧾. "
        expression = f"Amount: {sign}{gap}83 USD."
        text = prefix + expression + " End."
        for index in [1, 2] if "\n" in gap else [1]:
            assert not _claims(text, -value, schema, index)
            (row,) = _claims(text, value, schema, index)
            source = row["source"]
            assert (source["start"], source["end"]) == (len(prefix), len(prefix + expression))
            assert source["quote_sha256"] == sha256(expression.encode()).hexdigest()
            assert not tf.verify_source(text, source, -value)
            # Recomputing the hash of an otherwise valid second fragment cannot drop the sign.
            bare = "83 USD."
            cut = {**source, "start": text.index(bare), "quote_sha256": sha256(bare.encode()).hexdigest()}
            assert not tf.verify_source(text, cut, 83)


@pytest.mark.parametrize(
    "expression,field,value",
    [
        ("(83 руб.)", "amount.rub", -83),
        ("(83.00 USD)", "amount.usd", -83),
        ("USD (83)", "amount.usd", -83),
        ("(83) EUR", "amount.eur", -83),
        ("€\u202f−\u00a083", "amount.eur", -83),
        ("+\u00a0£83", "amount.gbp", 83),
        ("₽ минус 83,50", "amount.rub", -83.5),
        ("−₽83 RUB", "amount.rub", -83),
        ("+83\u202f000,25 рубля", "amount.rub", 83000.25),
        ("$1,283.25", "amount.usd", 1283.25),
        ("1.283,25 EUR", "amount.eur", 1283.25),
        ("83 тыс. рублей", "amount.rub", 83000),
        ("−8,3 млн. рублей", "amount.rub", -8300000),
        ("0.83 million USD", "amount.usd", 830000),
        ("83k USD", "amount.usd", 83000),
        ("2 billion USD", "amount.usd", 2000000000),
    ],
)
def test_currency_and_scale_bind_to_the_exact_span(expression: str, field: str, value: int | float) -> None:
    quote = f"Amount: {expression}"
    assert tf._matches(value, quote, field) == [(len("Amount: "), len(quote))]
    assert tf.supports(value, quote, field)
    assert not tf.supports(-value, quote, field)
    assert not tf.supports(value, quote, "amount.jpy")
    for schema in [tf.TASK_FACT_SCHEMA, tf.TYPED_FACT_SCHEMA]:
        assert _claims(quote, value, schema, field=field)


@pytest.mark.parametrize(
    "quote",
    [
        "Amount: 83\u00a0000 USD.",
        "Amount: 83 00 USD.",
        "Amount: 83 0000 USD.",
        "Amount: 83'000 USD.",
        "Amount: 83,000 USD.",
        "Amount: 83.000 USD.",
        "Amount: 83.01 USD.",
        "Amount: 83e2 USD.",
        "Amount: 83 000,50 USD.",
        "Сумма 83 тыс. рублей.",
        "Amount: 83 million USD.",
        "Сумма 83 млрд рублей.",
        "Сумма 83\nтысячи рублей.",
        "Amount: 83 m USD.",
        "Amount is between 83 and 92 USD.",
        "Amount is between 60 and 83 USD.",
        "Amount: 83–90 EUR.",
        "Amount: 68 – 83 EUR.",
        "Amount: 83 to 90.",
        "Сумма от 83 до 90 рублей.",
        "Сумма 83 руб. — 90 руб.",
        "Сумма строго больше 83 рублей.",
        "Сумма не более 83 рублей.",
        "Сумма порядка 83 рублей.",
        "Сумма примерно 83 рубля.",
        "Amount: ≤ 83.",
        "Amount: >83.",
        "Amount: ~83 USD.",
        "Amount: 83 ± 4 USD.",
        "Amount: 83 USD or more.",
        "Amount: approximately 83.",
        "Approx. amount 83.",
        "Сумма 83 руб. примерно.",
        "Amount 83, approximately.",
        "Amount 83, give or take 4.",
        "Amount 83, more or less.",
        "Amount 83 USD, amount 92 USD.",
        "Amount 90 USD, amount 83 USD.",
        "Estimated amount is 83.",
        "Amount: at least 83 USD.",
        "Amount: 83%.",
        "Amount: 83 kg.",
        "Amount: 83\nkg.",
        "Amount: 83\nboxes.",
        "Amount: 83 pieces.",
        "Сумма 83 шт.",
        "Amount: 83 cents.",
        "Amount: 83 USD / month.",
        "Amount: 83 USD + 5 USD.",
        "Amount: $83 EUR.",
        "Amount: (-83).",
        "Amount: (83 USD.",
        "Amount: --83 USD.",
        "Amount: minus +83 USD.",
        "Amount: (83.00 USD).",
        "Amount: +\n−83 USD.",
        "Сумма (83 руб.)",
        "Order 83, amount 12.",
        "Quantity 83, amount 12.",
        "Скидка 83%, сумма 20 рублей.",
        "Остаток 83 руб., сумма оплаты 20 руб.",
        "Invoice REF-83.",
    ],
)
def test_fragment_unit_or_bound_does_not_confirm_amount(quote: str) -> None:
    assert not tf.supports(83, quote, "amount")
    for schema in [tf.TASK_FACT_SCHEMA, tf.TYPED_FACT_SCHEMA]:
        for index in range(len(TaskFragments(quote, "payment").items)):
            assert not _claims(quote, 83, schema, index)


@pytest.mark.parametrize(
    "text",
    ["Сумма оплаты 83 руб., остаток 93 руб.", "Order 9, amount 83 EUR.", "Сумма 83 рублей после скидки 20%.", "Amount is exactly 83 RUB."],
)
def test_another_numeric_field_does_not_hide_the_amount(text: str) -> None:
    assert _claims(text, 83, tf.TYPED_FACT_SCHEMA)


def test_amounts_are_not_substrings_or_rounded_float_products() -> None:
    assert not _claims("Сумма 83 тыс. кг.", 83000, tf.TYPED_FACT_SCHEMA)
    assert _claims("Amount 83 USD and quantity 2.", 83, tf.TYPED_FACT_SCHEMA)
    assert _claims("Сумма 83 руб. и комиссия 3 руб.", 83, tf.TYPED_FACT_SCHEMA)
    n = 123456789012345678901234567891
    with localcontext() as context:
        context.prec = 6
        assert tf.supports(n * 1000, f"Amount: {n} thousand EUR.", "amount.eur")
        assert not tf.supports(n * 1000 + 1, f"Amount: {n} thousand EUR.", "amount.eur")
    assert not tf.supports("83%", "Amount: 83%.", "amount")
    assert not tf.supports(" 83", "Amount: minus 83 USD.", "amount")
    assert not tf.supports("83", "Amount: 83.50 USD.", "amount")
    assert not tf.supports(83, "Amount: 83.", "amount.usd")
    assert tf.supports("83", "Record amount 83 in the invoice.", "invoice.amount")
    assert not tf.supports(83, "Batch 00083.", "batch.serial")
    assert tf.supports("00083", "Batch 00083.", "batch.serial")
