"""Task fact extraction, with adversarial answers from both protocol generations."""

from __future__ import annotations

import json
import time
from itertools import permutations
from unittest.mock import patch

import pytest

from .compat_v2 import task_facts as tf
from era.core.situation_fragments import TaskFragments
from era.experience.task_facts import ground_task_facts
from era.models.codex_schema import check_local
from . import test_postgres_storage

cluster = test_postgres_storage.cluster


def _typed(f, index, fact, subject, value, **extra):
    row = dict(
        fact=fact,
        subject=subject,
        value=value,
        role=tf.fact_role(fact),
        mode="asserted",
        time="current",
        fragment_id=f.items[index]["fragment_id"],
        replaces_fragment_id=None,
    )
    return {**row, **extra}


def _verify(f, claims):
    out = {"schema": tf.TYPED_FACT_SCHEMA, "facts": list(claims)}
    check_local(out, tf.task_fact_response_format()["json_schema"]["schema"])
    return tf.verify_claims(f, [{"fact": claims[0]["fact"]}], out)


@pytest.mark.parametrize(
    "fact, text, value, valid",
    [
        ("permit.granted", "Permission has been granted.", True, True),
        ("permit.granted", "In this request, permission has already been granted.", True, True),
        ("permit.granted", "Application for a permit granted.", True, False),
        ("permit.granted", "Permission request approved.", True, False),
        ("permit.granted", "Нужно получить разрешение.", True, False),
        ("permit.granted", "Разрешение получено.", True, True),
        ("permit.granted", "Разрешение получено. Уточнение: разрешение аннулировано.", True, False),
        ("permit.granted", "Заявка на разрешение зарегистрирована.", True, False),
        ("permit.granted", "Permission was granted but has been revoked.", True, False),
        ("permit.granted", "Разрешение отозвано.", True, False),
        ("permit.granted", "Access is authorized.", True, False),
        ("permit.granted", "Разрешение не предоставлено.", True, False),
        ("document.attached", "No document attached.", True, False),
        ("archive.available", "Доступ к архиву предоставлен.", True, True),
        ("report.available", "Report is available.", True, False),
        ("order.amount", "Заказ № 75, сумма к оплате 480 рублей.", 75, False),
        ("order.amount", "Заказ № 75, сумма к оплате 480 рублей.", 480, True),
        ("amount", "The amount is 75,000 RUB.", 75, False),
        ("amount", "Сумма 75 000 руб.", 75, False),
        ("amount", "Сумма 75 000 руб.", 75000, True),
        ("payment.rub", "The fee is 19 USD, 22 RUB.", 19, False),
        ("amount", "Invoice 81, amount 92 RUB.", 81, False),
        ("amount", "Amount minus 81 RUB.", -81, True),
        ("amount", "Сумма минус 11.", 11, False),
        ("amount", "Amount 19 RUB. Route to Bern instead of Zurich.", 19, True),
        ("stand", "Target stand is Red. Do not use Red.", "Red", False),
        ("stand", "Red is no longer the target.", "Red", False),
        ("stand", "Перенесите со стенда Red на стенд Blue.", "Red", False),
        ("stand", "Перенесите со стенда Red на стенд Blue.", "Blue", True),
        ("machine", "Machine code was xX9. Current code ZZ03.", "xX9", False),
        ("batch.serial", "Batch 00109.", 109, False),
        ("batch.serial", "Batch 00109.", "00109", True),
    ],
)
def test_grounding_and_replay(fact, text, value, valid):
    f = TaskFragments(text, "scope")
    claim = _typed(f, 0, fact, f.items[0]["text"].split()[0], value)
    old = {k: claim[k] for k in ("fact", "value", "fragment_id")}
    for result in (_verify(f, [claim]), tf.verify_claims(f, [{"fact": fact}], dict(schema=tf.TASK_FACT_SCHEMA, facts=[old]))):
        assert bool(result) == valid
        if result:
            source = result[0]["source"]
            assert tf.verify_source(text, source, value, fact)
            assert not tf.verify_source(text + " Revision.", source, value, fact)
            assert not tf.verify_source(text, {**source, "policy": "era-task-text-v2"}, value, fact)


@pytest.mark.parametrize("sign", ["−", "−₽", "-", "минус ", "minus "])
@pytest.mark.parametrize("num", [7, 11, 13, 27])
def test_signed_numbers(sign, num):
    text = f"Payment {sign}{num} RUB"
    assert not tf.supports(num, text, "payment.amount")
    assert tf.supports(-num, text, "payment.amount")


@pytest.mark.parametrize("key", ["file.exists", "api.reachable", "cache.ready", "db.online", "mail.enabled", "database.available", "accessible.file"])
def test_live_facts_require_an_adapter(key):
    assert not tf.supports(True, f"The {key.split('.')[0]} is available.", key)


def test_typed_replacement_and_conflict_ignore_proposal_order():
    f = TaskFragments("Zone A19. Zone B12. Zone suspended.", "dispatch")
    a = _typed(f, 0, "zone", "Zone", "A19")
    b = _typed(f, 1, "zone", "Zone", "B12")
    for pair in permutations([a, b]):
        assert _verify(f, pair) == []
    b["replaces_fragment_id"] = a["fragment_id"]
    for pair in permutations([a, b]):
        (row,) = _verify(f, pair)
        assert row["value"] == "B12"
        source = row["source"]
        assert tf.verify_source(f.task_text, source, "B12", "zone")
        assert not tf.verify_source(f.task_text, {**source, "assertion": {**source["assertion"], "mode": "requested"}}, "B12", "zone")
    withdrawn = _typed(f, 2, "zone", "Zone", "B12", mode="revoked")
    for pack in permutations([withdrawn, a, b]):
        assert _verify(f, pack) == []


def test_typed_extraction_is_requested_and_exact():
    text = "Route to Chester."
    f = TaskFragments(text, "dispatch")
    claim = _typed(f, 0, "destination", "Route", "Chester")
    for change in (
        {"mode": "denied"},
        {"mode": "conditional"},
        {"time": "future"},
        {"role": "origin"},
        {"subject": "Other"},
        {"replaces_fragment_id": "not-in-scope"},
    ):
        assert not _verify(f, [{**claim, **change}])
    from .test_semantic_fields import _reading
    from era.core.semantic_fields import response_format

    _, answer = _reading(text, "Route", "destination", "destination", "Chester", "Chester")
    answer["coverage"] = [f.items[0]["fragment_id"]]
    for entry in answer["entities"] + answer["claims"]:
        entry["fragment_id"] = f.items[0]["fragment_id"]
    with patch("era.experience.semantic_reading.llm.ask_role_json", return_value=answer) as call:
        (row,) = ground_task_facts(text, "dispatch", [{"fact": "destination", "op": "eq", "value": "Chester"}])
        assert row["source"]["witness"]["subject"] == "Route"
        assert [x.args[0] for x in call.call_args_list] == ["fa", "verifier"]
        assert all(x.kwargs["response_format"] == response_format() for x in call.call_args_list)
    with pytest.raises(tf.TaskFactError):
        tf.verify_claims(f, [{"fact": "destination"}], dict(schema=tf.TYPED_FACT_SCHEMA, facts=[claim, {k: v for k, v in claim.items() if k != "time"}]))


def test_observation_object_lifetime_and_owner_revocation(cluster, tmp_path):
    from era.hosts.autonomy import AutonomyService, CoreBackend
    from era.hosts.host_signing import sign_host_event, provision_host_key

    class Backend(CoreBackend):
        def bind_namespace(self, namespace):
            self.namespace = namespace

        def begin(self, session, envelope, operation_id):
            return {"task_id": operation_id[-20:], "agent_id": "reader"}

    s = AutonomyService(tmp_path, "observations", Backend())
    try:
        s.activate("active", "project", tmp_path, "client", "local", [], learning=False)
        s.begin_task("active", "request", "Check source")
        key = provision_host_key(s.root)
        path = s.root / "observation-bindings.json"
        source = dict(kind="resource_json", path="report.json")
        binding = dict(fact="file.exists", source=source, selector=["ok"], predicate="scalar", ttl_seconds=20)
        path.write_text(json.dumps({"approved": dict(tool_name="check", binding=binding)}), "utf8")

        def observe(event, resource, age):
            evidence = dict(
                event="observation_source", binding_id="approved", tool_name="check", source=resource, source_value={"ok": True}, observed_at=time.time() - age
            )
            body = dict(event_id=event, namespace=s.namespace, session_id="active", task_key="request", observation=evidence)
            return s.accept_host_event(sign_host_event(key, body))

        def visible():
            state = s.session_task("active", "request")["situation"]
            return s._trusted_situation(state, session_id="active", task_key="request")["facts"].get("file.exists")

        with pytest.raises(PermissionError, match="observation_source_mismatch"):
            observe("wrong", {**source, "path": "other.json"}, 1)
        observe("old", source, 30)
        assert visible() is None
        observe("new", source, 1)
        assert visible() is True
        path.write_text("{}", "utf8")
        assert visible() is None
    finally:
        s.close()


@pytest.mark.parametrize("old,new", [("B17", "B71"), ("HW3", "WH3"), ("Q12", "Q21")])
@pytest.mark.parametrize(
    "template",
    [
        "Machine code {old}. Correction: use {new}.",
        "Код {old}. Теперь используйте {new}.",
        "Machine code {old}. Use {new} instead.",
        "Код {old}. Новый код {new}.",
    ],
)
def test_late_correction_when_fa_only_reports_old(old, new, template):
    f = TaskFragments(template.format(old=old, new=new), "request")
    a = _typed(f, 0, "machine.code", old, old)
    b = _typed(f, 1, "machine.code", new, new)
    assert _verify(f, [a]) == []
    for pair in permutations([a, b]):
        (row,) = _verify(f, pair)
        assert row["value"] == new
        assert tf.verify_source(f.task_text, row["source"], new, "machine.code")


def test_revision_for_another_parameter_does_not_change_price():
    assert tf.supports(136, "Payment 136 RUB.", "payment.rub", following=" Correction: destination Riga.")
