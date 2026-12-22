"""A volunteered claim cannot remove its qualifiers by choosing a shorter citation."""

from __future__ import annotations

import hashlib
from itertools import permutations

import pytest

from .compat_v2 import task_facts as tf
from era.core.situation_fragments import TaskFragments


def _check(text, key, value, *, index=0, expected=True):
    frames = TaskFragments(text, "job")
    citation = frames.items[index]
    claim = dict(fact=key, value=value, fragment_id=citation["fragment_id"])
    assertion = dict(subject=citation["text"].split()[0], time="current", role=tf.fact_role(key), mode="asserted", replaces_fragment_id=None)
    span = frames.resolve(citation["fragment_id"])
    for typed in (False, True):
        response = dict(schema=tf.TYPED_FACT_SCHEMA if typed else tf.TASK_FACT_SCHEMA, facts=[{**claim, **(assertion if typed else {})}])
        rows = tf.verify_claims(frames, [dict(fact=key)], response)
        assert bool(rows) == expected
        evidence = dict(
            kind="task_text",
            fact=key,
            policy=tf.TASK_TEXT_POLICY,
            start=span["start"],
            end=span["end"],
            quote_sha256=hashlib.sha256(citation["text"].encode()).hexdigest(),
            task_sha256=frames.task_sha256,
            assertion=dict(subject=assertion["subject"], time="current", role=assertion["role"], mode="asserted", replaces=None) if typed else None,
        )
        assert tf.verify_source(text, evidence, value, key) == expected
        assert not tf.verify_source(text, {**evidence, "policy": "era-task-text-v3"}, value, key)
        if expected:
            assert rows[0]["source"] == evidence


@pytest.mark.parametrize(
    "positive,negative",
    [
        ("Есть действующее разрешение.", "Есть просроченное разрешение."),
        ("Разрешение получено.", "Разрешение получено. Срок его действия закончился."),
        ("Оператору выдано разрешение.", "Оператору выдано заявление на разрешение."),
        ("Разрешение выдано. Начинайте.", "Начинайте, только когда разрешение выдано."),
        ("Permission has been granted.", "Permission hasn’t been granted."),
        ("Permission is granted.", "Proceed only once permission is granted."),
        ("Permission is granted in writing.", "Assume for discussion that permission is granted."),
        ("The permit is valid.", "The permit is valid for another project."),
        ("Permission is granted for this job.", "The request for permission is granted for this job."),
    ],
)
def test_permit_is_current_not_a_request(positive, negative):
    _check(positive, "permit.granted", True)
    _check(negative, "permit.granted", True, expected=False)


def test_wrong_object_or_assertion_type():
    _check("Permission for printing is granted.", "printing.permit.granted", True)
    _check("Permission for reading is granted.", "printing.permit.granted", True, expected=False)
    _check("No permission granted.", "permit.granted", "granted", expected=False)


@pytest.mark.parametrize(
    "suffix",
    [
        "Меняем код на Z08.",
        "Замените его на Z08.",
        "Change the code to Z08.",
        "It has been replaced by Z08.",
        "Код больше недействителен.",
        "Machine code Z08.",
        "Код машины Z08.",
        "The code has expired.",
    ],
)
def test_missing_correction(suffix):
    _check("Machine code P08. " + suffix, "machine.code", "P08", expected=False)


def test_conflicting_unqualified_readings_are_symmetric():
    both = "Machine code P08. Machine code Z08."
    for i, value in enumerate(["P08", "Z08"]):
        _check(both, "machine.code", value, index=i, expected=False)
    _check("Machine code P08. Machine code P08.", "machine.code", "P08", index=1)
    _check("Код машины P08. Код действует.", "machine.code", "P08")
    _check("Machine code P08. Serial 1242.", "machine.code", "P08")


def test_explicit_correction_is_order_independent():
    for text in ("Код машины P08. Меняем код на Z08.", "Machine code P08. Change the code to Z08."):
        frames = TaskFragments(text, "job")
        for claims in permutations([dict(fact="machine", value=v, fragment_id=frames.items[i]["fragment_id"]) for i, v in enumerate(["P08", "Z08"])]):
            (row,) = tf.verify_claims(frames, [{"fact": "machine"}], dict(schema=tf.TASK_FACT_SCHEMA, facts=list(claims)))
            assert row["value"] == "Z08" and tf.verify_source(text, row["source"], "Z08", "machine")


@pytest.mark.parametrize(
    "text",
    [
        "Avoid stand Moss.",
        "Исключите стенд Moss.",
        "Целевой стенд Moss. Работа с ним запрещена.",
        "Choose any stand except Moss.",
        "Moss must not be used.",
        "Moss is prohibited.",
        "Используйте Wine, исключите Moss.",
        "Avoid Moss, use Wine.",
        "Do not use Moss. Use Wine.",
        "Send to Wine, not Moss.",
        "We discussed Moss.",
    ],
)
def test_prohibition_is_specific(text):
    _check(text, "stand", "Moss", expected=False)
    if "Wine" in text:
        _check(text, "stand", "Wine", index=1 if ". Use" in text else 0)


@pytest.mark.parametrize(
    "route",
    [
        "{a} → {b}",
        "{b} ← {a}",
        "Move {a} to {b}.",
        "От стенда {a} к стенду {b}.",
        "Начальная точка {a}, конечная точка {b}.",
        "Перенос на {b} со стенда {a}.",
        "{a} is the source, {b} is the destination.",
        "{b} is the destination, {a} is the source.",
        "Send from {a} via Delta to {b}.",
        "{a} → Delta → {b}.",
        "{a} sends data to {b}.",
    ],
)
def test_each_endpoint_and_both_directions(route):
    for a, b in permutations(["Moss", "Wine"]):
        text = route.format(a=a, b=b)
        for key, good, wrong in [("destination", b, a), ("origin", a, b)]:
            _check(text, key, good)
            _check(text, key, wrong, expected=False)
            if "Delta" in text:
                _check(text, key, "Delta", expected=False)


@pytest.mark.parametrize("phrase", ["К оплате", "Сумма к переводу", "Утверждено", "Current bill", "Approved value"])
def test_payment_label_in_a_multi_field_instruction(phrase):
    text = "Previous bill 108 RUB. " + phrase + " 105 RUB. Destination Lisbon."
    _check(text, "payment.rub", 105, index=1)
    _check(text, "payment.rub", 108, index=0, expected=False)


@pytest.mark.parametrize(
    "text", ["Разрешение получено. Срок его действия ещё не истёк.", "Permission is granted. It has not expired.", "Разрешение получено и не отозвано."]
)
def test_negative_of_revocation_does_not_cancel_an_explicit_grant(text):
    _check(text, "permit.granted", True)
    _check(text + " Оно отозвано.", "permit.granted", True, expected=False)
    _check("Срок ещё не истёк.", "permit.granted", True, expected=False)


@pytest.mark.parametrize("text", ["Сумма 91 рубль по счёту 18.", "Amount 91 USD for order 18."])
def test_payment_and_different_document_number(text):
    _check(text, "amount", 91)
    _check(text, "amount", 18, expected=False)
