"""Paired grant, correction and replay checks on the two accepted wire formats."""

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import pytest

from .compat_v2 import task_facts as tf
from era.hosts.standalone_session import StandaloneSession


def _verify(text: str, fact: str, value: str | int | bool, positive: bool, at: int = 0) -> None:
    f = tf.TaskFragments(text, "job")
    for typed in (False, True):
        item = f.items[at]
        claim = dict(fact=fact, value=value, fragment_id=item["fragment_id"])
        if typed:
            claim.update(role=tf.fact_role(fact), mode="asserted", time="current", subject=item["text"].split()[0], replaces_fragment_id=None)
        result = tf.verify_claims(f, [{"fact": fact}], dict(schema=tf.TYPED_FACT_SCHEMA if typed else tf.TASK_FACT_SCHEMA, facts=[claim]))
        assert bool(result) == positive
        if positive:
            source = result[0]["source"]
            binding = tf.value_binding(text, source, value)
            assert binding and tf.verify_source(text, source, value, fact, binding=binding)
            assert not tf.verify_source(text, source, value, fact, binding={**binding, "start": binding["start"] + 1})
            assert not tf.verify_source(text, source, value, fact, binding={**binding, "role": "unknown"})
            assert not tf.verify_source(text, {**source, "policy": "era-task-text-v4"}, value, fact, binding=binding)


@pytest.mark.parametrize(
    "positive,negative",
    [
        ("Разрешение на вход в цех выдано и действует.", "Разрешение на вход в цех выдано. Начало действия через неделю."),
        ("Permission to publish the report has been granted.", "Permission to publish the report has been granted. It starts next Monday."),
        ("Разрешение на работы продлено и действительно сегодня.", "Разрешение выдано. Оно утратило юридическую силу."),
        ("Permission is granted with immediate effect.", "Permission is granted with effect from next Friday."),
        ("Разрешение выдано в письменной форме.", "Разрешение выдано. Запись внесена по ошибке."),
        ("Permission has been granted. This is correct.", "Permission has been granted. This statement is false."),
        ("Permission to import the file is granted.", "Permission to import the file is still pending."),
        ("Разрешение на вход в здание выдано.", "Разрешение на вход в здание выдано. Вступит в силу через три дня."),
        ("Permission granted. It is valid today.", "Permission granted. Effective in two weeks."),
        ("The permit is valid now.", "The permit is valid for a different account."),
        ("Разрешение выдано. Срок действия ещё не истёк.", "Доступ разрешён."),
        ("Permission is granted.", "Access is authorized."),
    ],
)
def test_permit_validity(positive: str, negative: str) -> None:
    _verify(positive, "permit.granted", True, True)
    _verify(negative, "permit.granted", True, False)


@pytest.mark.parametrize(
    "positive,negative",
    [
        ("После ремонта код оставили без изменений.", "После ремонта присвоен код Z91 взамен прежнего."),
        ("Use P08.", "Use only XJ992."),
        ("It is confirmed.", "The supervisor corrected it to Y8."),
        ("The listing is accurate.", "Amend the listing to JK77 before use."),
        ("Код действует.", "Взамен него используйте Q4."),
        ("It remains active.", "It has been deactivated permanently."),
        ("It is unchanged.", "The code was decommissioned."),
        ("The operator confirmed P08.", "It has been superseded by V7."),
    ],
)
def test_code_when_other_fragment_omitted(positive: str, negative: str) -> None:
    _verify("Machine code P08. " + positive, "machine.code", "P08", True)
    _verify("Machine code P08. " + negative, "machine.code", "P08", False)


def test_current_and_replaced_code() -> None:
    text = "Machine code P08. The operator corrected it to J4."
    _verify(text, "machine.code", "P08", False)
    _verify(text, "machine.code", "J4", True, 1)
    _verify("Machine code J4 and invoice ID P08.", "machine.code", "P08", False)
    _verify("Machine code J4 and invoice ID P08.", "machine.code", "J4", True)


def test_repeated_id_is_pinned_to_field() -> None:
    text = "Invoice number 7249 and batch number 7249."
    fact = "batch.serial"
    _verify(text, fact, 7249, True)
    binding = tf.value_binding(text, dict(start=0, end=len(text), fact=fact), 7249)
    assert binding and binding["start"] == text.rindex("7249") and binding["end"] == text.rindex("7249") + 4
    _verify("Invoice number 7249 and batch number 1820.", fact, 7249, False)


def test_missing_role_prompts_without_leaking_proposed_values() -> None:
    owner = Mock()
    owner.service.namespace = "test"
    owner._sid.return_value = "sid"
    owner.service.db.execute.return_value.fetchone.return_value = (json.dumps({"facts": [], "unconfirmed_roles": ["permission"]}),)
    with patch("era.hosts.standalone_session.lease_active", return_value=True):
        payload = StandaloneSession._deliver(owner, "instruction", {"artifacts": []})
        assert payload["task_fact_verification"] == dict(
            status="unconfirmed", reason="current_evidence_required", confirm=["permission"], automatic_retry=False
        )
        good = {"borrow_id": "b1", "artifacts": [{"id": "published"}]}
        owner.service.session_task.return_value = {"borrow_id": "b1", "slice": good}
        owner.service.backend.validate_replay.return_value = True
        # A visible card alone does not establish complete coverage. Preserve
        # its content without exposing an unconfirmed role or mutating the receipt.
        delivered = StandaloneSession._deliver(owner, "instruction", good)
        assert delivered == {**good, "ready_to_execute": False}
        assert "ready_to_execute" not in good
        owner.service.backend.validate_replay.assert_called_once()
        owner.service.backend.validate_replay.return_value = False
        held = StandaloneSession._deliver(owner, "instruction", good)
        assert not held["artifacts"] and held["historical"]
        assert held["availability"]["reason"] == "delivery_changed_or_revoked"


@pytest.mark.parametrize(
    "text",
    [
        "Maintenance replaced machine code Q9 with Pr13.",
        "The old machine code Q9 was replaced by Pr13.",
        "Диспетчеры заменили код машины Q9 на Pr13.",
        "В журнале старый код Q9 заменён на Pr13.",
        "Код Q9 был заменён на Pr13.",
        "В цехе код машины изменили с Q9 на Pr13.",
        "Код был изменён с Q9 на Pr13.",
        "The machine code was updated from Q9 to Pr13.",
        "Machine code changed from Q9 to Pr13.",
    ],
)
def test_same_sentence_change(text: str) -> None:
    _verify(text, "machine.code", "Q9", False)
    _verify(text, "machine.code", "Pr13", True)


@pytest.mark.parametrize(
    "text",
    [
        "Код не изменили с Q9 на Pr13.",
        "The machine code was not updated from Q9 to Pr13.",
        "Код изменили с Q9 на Pr13. Код Pr13 заблокирован.",
        "Machine code changed from Q9 to Pr13. Machine code changed from Pr13 to T4.",
    ],
)
def test_unconfirmed_transition_target(text: str) -> None:
    _verify(text, "machine.code", "Pr13", False)


@pytest.mark.parametrize(
    "allowed,rejected",
    [
        ("Диспетчер выдал разрешение на вход.", "Диспетчер выдал заявление на разрешение на вход."),
        ("The crew holds a valid permit for diving.", "The crew holds an expired permit for diving."),
        ("The city issued a street closure permit effective today.", "The city issued a street closure permit effective tomorrow."),
        ("Редакция выдала разрешение на публикацию.", "Редакция отозвала разрешение на публикацию."),
        ("The permit is valid. It expires tomorrow.", "The permit was issued. It starts tomorrow."),
    ],
)
def test_active_grant(allowed: str, rejected: str) -> None:
    _verify(allowed, "permit.granted", True, True)
    _verify(rejected, "permit.granted", True, False)
