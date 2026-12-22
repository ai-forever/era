"""Endpoint polarity and direction are inferred from the instruction, even for an incorrect FA claim."""

from __future__ import annotations

import hashlib
from itertools import permutations

import pytest

from .compat_v2 import task_facts as tf
from era.core.situation_fragments import TaskFragments


def _check(text: str, value: str, role: str, expected: bool, fragment: int = 0) -> None:
    fragments = TaskFragments(text, "route")
    item = fragments.items[fragment]
    span = fragments.resolve(item["fragment_id"])
    fact = "stand" if role == "destination" else "origin"
    for typed in (False, True):
        claim = dict(fact=fact, value=value, fragment_id=item["fragment_id"])
        assertion = None
        if typed:
            claim.update(subject=value, role=role, time="current", mode="asserted", replaces_fragment_id=None)
            assertion = dict(subject=value, role=role, time="current", mode="asserted", replaces=None)
        response = dict(schema=tf.TYPED_FACT_SCHEMA if typed else tf.TASK_FACT_SCHEMA, facts=[claim])
        accepted = tf.verify_claims(fragments, [dict(fact=fact)], response)
        assert bool(accepted) == expected
        source = dict(
            kind="task_text",
            task_sha256=fragments.task_sha256,
            start=span["start"],
            end=span["end"],
            quote_sha256=hashlib.sha256(item["text"].encode()).hexdigest(),
            fact=fact,
            policy=tf.TASK_TEXT_POLICY,
            assertion=assertion,
        )
        assert tf.verify_source(text, source, value, fact) == expected
        if expected:
            assert accepted[0]["source"] == source


@pytest.mark.parametrize(
    "sentence",
    [
        "Replicate the log from {a} onto {b}.",
        "{a} is the sending server and {b} is the receiving server.",
        "{b} is the receiving server and {a} is the sending server.",
        "Use {b} as the receiving node and {a} as the sending node.",
        "Stand {a} holds the source replica and stand {b} holds the destination replica.",
        "Stand {a} transmits the copy to stand {b}.",
        "Стенд {a} — место отправки, {b} — место прибытия.",
        "Стенд {b} — пункт назначения, стенд {a} — пункт отправления.",
        "Стенд {b} принимает файлы от {a}.",
        "Стенд {a} передаёт данные на {b}.",
    ],
)
def test_role_belongs_to_named_endpoint(sentence: str) -> None:
    for source, target in permutations(("Quartz", "Pearl")):
        text = sentence.format(a=source, b=target)
        for node in (source, target):
            _check(text, node, "origin", node == source)
            _check(text, node, "destination", node == target)


@pytest.mark.parametrize(
    "text",
    [
        "Send from Aspen through Cedar to Maple.",
        "Maple is the destination and Cedar is the intermediate hub, Aspen is the source.",
        "Стенд Cedar — транзитный узел, Maple — пункт назначения, Aspen — источник.",
        "Aspen → Cedar → Maple.",
    ],
)
def test_an_intermediate_has_neither_terminal_role(text: str) -> None:
    for role, expected in [("origin", "Aspen"), ("destination", "Maple")]:
        for node in ("Aspen", "Cedar", "Maple"):
            _check(text, node, role, node == expected)


@pytest.mark.parametrize(
    "text",
    [
        "Стенд Ash под строгим запретом.",
        "Стенд Ash находится в перечне запрещённых целей.",
        "Ash is the only prohibited target.",
        "Choose Ash for deployment only if access is granted.",
        "If authorized, select Ash.",
        "Deploy to Ash. This decision was cancelled.",
        "Стенд Ash выбран. Это решение отменено.",
        "Ash is a former destination.",
        "Do not send to Ash.",
        "Use Pine instead of Ash.",
        "Discuss the stand Ash.",
    ],
)
def test_no_admission_by_bare_mention_or_withdrawn_decision(text: str) -> None:
    _check(text, "Ash", "destination", False)


@pytest.mark.parametrize(
    "text",
    [
        "Avoid Ash and use Pine.",
        "Use Pine, never use Ash.",
        "Стенд Ash запрещён, используйте Pine.",
        "Стенд Pine включён в список разрешённых, стенд Ash — в список запрещённых.",
        "Ash is excluded and Pine is the only permitted destination.",
    ],
)
def test_rejection_does_not_spread_to_other_action(text: str) -> None:
    _check(text, "Ash", "destination", False)
    _check(text, "Pine", "destination", True)


def test_selective_citation_cannot_omit_a_prohibition() -> None:
    _check("Do not use Oak. Use Oak.", "Oak", "destination", False, 1)
    _check("Forbidden destinations:\nChoose Oak.", "Oak", "destination", False, 1)
    _check("Do not use Ash. Use Oak.", "Oak", "destination", True, 1)


@pytest.mark.parametrize("lead", ["Ceiling 250 GBP, amount not set", "Сервис недоступен", "Previous machine code L7"])
def test_unrelated_field_on_previous_line_does_not_veto_destination(lead: str) -> None:
    _check(lead + "\nDestination Aspen", "Aspen", "destination", True, 1)


@pytest.mark.parametrize(
    "tail,active",
    [
        ("This instruction is now suspended.", False),
        ("This instruction is now suspended. It is now reinstated.", True),
        ("This instruction is suspended. It is now reinstated. This instruction is on hold.", False),
        ("This instruction is on hold. It may be reinstated.", False),
        ("This instruction is suspended. It is not reinstated.", False),
        ("This instruction is suspended. The penalty was cancelled.", False),
        ("This instruction is suspended. The penalty was cancelled. It is now restored.", False),
        ("The penalty was cancelled.", True),
        ("This decision was cancelled. This instruction is now reinstated.", False),
        ("The stand Indigo is prohibited.", True),
        ("Эта инструкция приостановлена.", False),
        ("Эта инструкция приостановлена. Штраф отменён.", False),
        ("Это указание приостановлено. Указание снова действует.", True),
        ("Эта инструкция приостановлена. Она будет восстановлена.", False),
        ("Эта инструкция приостановлена. Она восстановлена только при условии оплаты.", False),
        ("Штраф отменён.", True),
    ],
)
def test_suspension_applies_to_the_instruction(tail: str, active: bool) -> None:
    _check("Use Citrine. " + tail, "Citrine", "destination", active)
