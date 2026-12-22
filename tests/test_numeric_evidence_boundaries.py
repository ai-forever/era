"""Reproduce the numeric failure modes with independent values and both FA schemas."""

from __future__ import annotations

import hashlib

import pytest

from .compat_v2 import task_facts as tf
from era.core.situation_fragments import TaskFragments


def _propose(text: str, field: str, value: object, index: int = 0) -> dict | None:
    fragments = TaskFragments(text, "verified-amount")
    item = fragments.items[index]
    results = []
    for schema in (tf.TASK_FACT_SCHEMA, tf.TYPED_FACT_SCHEMA):
        claim = dict(fact=field, fragment_id=item["fragment_id"], value=value)
        if schema == tf.TYPED_FACT_SCHEMA:
            claim.update(role=tf.fact_role(field), time="current", mode="asserted", subject=item["text"].split()[0], replaces_fragment_id=None)
        rows = tf.verify_claims(fragments, [{"fact": field}], {"schema": schema, "facts": [claim]})
        results.append(bool(rows))
        if rows:
            (row,) = rows
            source = row["source"]
            binding = tf.value_binding(text, source, value)
            assert binding and tf.verify_source(text, source, value, field, binding=binding)
            literal = text[binding["start"] : binding["end"]]
            assert hashlib.sha256(literal.encode()).hexdigest() == binding["literal_sha256"]
            assert not tf.verify_source(text, source, value, field, binding={**binding, "end": binding["end"] + 1})
    assert results[0] == results[1]
    return rows[0]["source"] if rows else None


@pytest.mark.parametrize("power", [53, 54, 60])
@pytest.mark.parametrize("delta", [-2, -1, 0, 1, 2])
@pytest.mark.parametrize(
    "template",
    [
        "Batch {batch} and invoice number {other}.",
        "Order number {other}, batch ID {batch}.",
        "Invoice serial {other} and batch number {batch}.",
        "Партия № {batch} и номер счёта {other}.",
        "Номер заказа {other}, номер партии {batch}.",
        "Amount {other} USD, batch: {batch}.",
    ],
)
def test_adjacent_assignment_and_exact_receipt(power: int, delta: int, template: str) -> None:
    n = 2**power
    pattern = template.format(batch="{batch}", other=n + delta)
    left = pattern.index("{batch}")
    text = pattern.format(batch=n)
    for field in ("batch", "batch.serial"):
        source = _propose(text, field, n)
        assert source
        binding = tf.value_binding(text, source, n)
        assert binding and binding["start"] == left
        if delta:
            assert not _propose(text, field, n + delta)
            assert not tf.verify_source(text, source, n + delta, field)
        else:
            other = text.rfind(str(n)) if text.index(str(n)) == left else text.index(str(n))
            forged = {**binding, "start": other, "end": other + len(str(n))}
            assert not tf.verify_source(text, source, n, field, binding=forged)


@pytest.mark.parametrize("code", ["Zq:064", "Zq#064", "Zq/064", "Zq.064", "Zq-064", "Zq_064", "00064"])
def test_opaque_ids_retain_separators_and_case(code: str) -> None:
    text = f"Batch {code}, invoice number 64."
    assert _propose(text, "batch.serial", code)
    assert not _propose(text, "batch.serial", 64)
    assert not _propose(text, "batch.serial", "064")
    if code.startswith("Zq"):
        assert not _propose(text, "batch.serial", code.lower())


def test_distinct_owners_and_revisions() -> None:
    text = "Vendor ID 96 and customer ID 97."
    assert _propose(text, "customer.id", 97)
    assert not _propose(text, "customer.id", 96)
    assert _propose(text, "vendor.id", 96)
    assert not _propose("Invoice 96.", "batch", 96)
    assert not _propose("Batch 96 / 97.", "batch", 96)
    assert not _propose("Batch 96. Batch 97.", "batch", 96)
    assert not _propose("Batch 96. New batch 97.", "batch", 96)
    assert _propose("Batch 96. New batch 97.", "batch", 97, 1)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Сумма корректировки в рублях равна +94,00.", 94),
        ("Перечислите 94 рубля 07 копеек.", 94.07),
        ("Сумма договора 94 руб., знак минус.", -94),
        ("Сумма операции 94 рубля, знак отрицательный.", -94),
        ("Сумма 94 рубля. Знак суммы положительный.", 94),
        ("The negative amount is 94 dollars.", -94),
        ("Amount 94 dollars, with a negative sign.", -94),
        ("Amount 94 USD. Its sign is negative.", -94),
        ("Amount 94 dollars and fifty cents.", 94.5),
        ("Amount 94 EUR and zero cents.", 94),
        ("Amount 94. Values in thousands of dollars.", 94000),
        ("Сумма 94. Значения приведены в тысячах рублей.", 94000),
        ("Сумма 94 рубля, но окончательная сумма 99 рублей.", 99),
    ],
)
def test_complete_amount_evidence(text: str, expected: int | float) -> None:
    assert _propose(text, "amount", expected)
    assert not _propose(text, "amount", -expected)
    if expected != 94:
        assert not _propose(text, "amount", 94)


@pytest.mark.parametrize(
    "text",
    [
        "Amount +94. Its sign is negative.",
        "Сумма (94 руб.), знак плюс.",
        "Сумма 94 рубля, знак неизвестен.",
        "Amount 94 USD, sign not positive.",
        "Amount is 94 dollars and 130 cents.",
        "Amount 94 USD, which is only an estimate.",
        "Сумма 94 руб., это только оценка.",
        "Сумма — 94 рубля.",
        "Amount 94 dollars and 10 копеек.",
    ],
)
def test_unknown_or_contradictory_amount(text: str) -> None:
    for value in (94, -94):
        assert not _propose(text, "amount", value)


def test_changed_amount_supersedes_even_when_omitted() -> None:
    text = "Amount 94 USD. The amount has changed to 101 USD."
    assert not _propose(text, "amount", 94)
    assert _propose(text, "amount", 101, 1)
    assert _propose("Values in millions of euros. Amount 94.", "amount.eur", 94000000, 1)
    assert not _propose("Values in millions of euros. Amount 94.", "amount.eur", 94, 1)
    assert _propose("Amount 94 USD. The amount remains 94 USD.", "amount", 94)


@pytest.mark.parametrize(
    "text,actual,wrong",
    [
        ("В проводке указана сумма со знаком плюс, 75 рублей.", 75, -75),
        ("В проводке указана сумма со знаком минус, 75 рублей.", -75, 75),
        ("The ledger shows a net amount of +$75.00.", 75, -75),
        ("The ledger shows a net amount of -$75.00.", -75, 75),
        ("Сумма по акту сверки составила +75 рублей.", 75, -75),
        ("Сумма по акту сверки составила −75 рублей.", -75, 75),
        ("The original amount was 90 dollars and the amount now due is 75 dollars.", 75, 90),
        ("The original amount was 75 dollars and the amount now due is 90 dollars.", 90, 75),
        ("Сумма по новому тарифу составляет 75 рублей за месяц.", 75, 75000),
        ("Сумма по новому тарифу составляет 75 тысяч рублей за месяц.", 75000, 75),
        ("The amount charged for processing was 75 euros.", 75, 0.75),
        ("The amount charged for processing was 75 euro cents.", 0.75, 75),
        ("После перерасчёта сумма взноса снизилась с 95 до 75 рублей.", 75, 95),
        ("После перерасчёта сумма взноса выросла с 75 до 95 рублей.", 95, 75),
        ("Сумма взноса выросла с 37 до 89 рублей.", 89, 37),
        ("Amount decreased from 187 to 40 USD.", 40, 187),
        ("Сумма со знаком минус, 21 рубль 35 копеек.", -21.35, 21.35),
    ],
)
def test_posted_and_revised_amounts(text: str, actual: int | float, wrong: int | float) -> None:
    source = _propose(text, "amount", actual)
    assert source and not _propose(text, "amount", wrong)
    assert not tf.verify_source(text, source, wrong, "amount")


@pytest.mark.parametrize(
    "text",
    [
        "Сумма со знаком минус, +75 рублей.",
        "Сумма со знаком плюс, −75 рублей.",
        "The original amount was 75 dollars.",
        "Сумма взноса с 30 до 75 рублей.",
        "Amount from 25 to 75 euros.",
        "Amount 75 euro cents.",
    ],
)
def test_conflicting_sign_prior_or_range_cannot_confirm_nominal_amount(text: str) -> None:
    assert not _propose(text, "amount", 75)
    assert not _propose(text, "amount", -75)


@pytest.mark.parametrize(
    "text,field,accepted,other",
    [
        ("Payment verified by our reviewer equals +48 EUR.", "payment.eur", 48, -48),
        ("The fee entered by Finance is −48 USD.", "amount.usd", -48, 48),
        ("Стоимость хранения за неделю составляет 48 рублей.", "amount.rub", 48, 48000),
        ("Оплата проката за час равна 48 тысячам рублей.", "payment.rub", 48000, 48),
        ("The fee was adjusted from 64 GBP to 48 GBP.", "amount.gbp", 48, 64),
        ("The payment has been corrected from 48 euros to 64 euros.", "payment.eur", 64, 48),
        ("The charge amount was revised from 48 USD to -32 USD.", "amount.usd", -32, 48),
    ],
)
def test_attributed_periodic_and_revised_charges(text: str, field: str, accepted: int, other: int) -> None:
    source = _propose(text, field, accepted)
    assert source and not _propose(text, field, other)
    assert not tf.verify_source(text, source, other, field)


@pytest.mark.parametrize(
    "text",
    [
        "The fee recorded by our team is at least 48 EUR.",
        "The fee recorded by our team is not 48 EUR.",
        "The fee reported by Finance is approximately 48 EUR.",
        "Сумма доставки за неделю не превышает 48 рублей.",
        "Сумма аренды за сутки составляет 48 процентов.",
        "The fee was 48 euros.",
        "The previous fee was revised from 19 euros to 48 euros.",
        "The fee was revised from invoice 59 to 48 EUR.",
        "The fee was revised from 19 00 EUR to 48 EUR.",
        "The fee was revised from 19 EUR to between 48 and 55 EUR.",
    ],
)
def test_attribution_and_revision_are_not_evidence_of_equality_on_their_own(text: str) -> None:
    assert not _propose(text, "amount", 48)
