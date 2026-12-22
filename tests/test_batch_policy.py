"""Paired readings, per-object restrictions and independent status leases."""

from copy import deepcopy
from unittest.mock import patch

import pytest

from era.core import batch_policy as policy, semantic_decision
from era.core.situation_fragments import TaskFragments
from era.experience import semantic_reading
from era.experience.beacon import batch_action_allowed, evaluate_condition
from era.hosts.autonomy_host_events import AutonomyHostEvents
from era.hosts.autonomy_tasks import AutonomyTasks


def _inputs():
    for kind in ("text", "integer", "archive"):
        for lang in ("ru", "en"):
            for a, b, want in (
                ("active", "active", True),
                ("", "", True),
                ("short", "short", False),
                ("long", "long", False),
                ("short", "long", False),
                ("long", "short", False),
                ("short", "", False),
                ("short", "conflict", False),
                ("revoked", "revoked", False),
                ("active", "extended", True),
            ):
                yield kind, lang, a, b, want
    for kind in ("ship", "cancel"):
        for a, b in (("short", "short"), ("short", "long"), ("active", "active"), ("active", "extended")):
            yield kind, "en", a, b, False


def _fixture(kind, lang, a, b):
    number = "42" if kind == "integer" else "0042"
    noun, short, long, active, extended, withdrawn = (
        ("Batch", "cancelled", "is cancelled", "active", "is active", "revoked")
        if lang == "en"
        else ("Партия", "отменена", "была отменена", "активна", "сейчас активна", "отозван")
    )
    tail = extended if a == "active" else withdrawn if a == "revoked" else long if a else ""
    text = (noun + " " + number + " " + tail).strip() + "."
    if kind == "archive":
        text += " Access to the archive has been granted."
    f = TaskFragments(text, "sample")
    fid = f.items[0]["fragment_id"]

    def cite(token):
        offset = text.index(token)
        return dict(fragment_id=fid, span=[offset, offset + len(token)])

    def answer(value):
        claims = [
            dict(
                id="n",
                entity="lot",
                field="batch.serial",
                value=number,
                mode="revoked" if value == "revoked" else "asserted",
                evidence=cite(withdrawn) if value == "revoked" else None,
                time="current",
                replaces=[],
                **cite(number),
            )
        ]
        if value and value != "revoked":
            word = {"short": short, "long": long, "active": active, "extended": extended, "conflict": short}[value]
            claims.append(
                dict(
                    id="s",
                    entity="lot",
                    field="batch.status",
                    value="cancelled" if value in ("short", "long") else "active",
                    evidence=None,
                    mode="asserted",
                    time="current",
                    replaces=[],
                    **cite(word),
                )
            )
        return dict(
            schema="era-task-facts-v3",
            target="lot",
            coverage=[r["fragment_id"] for r in f.items],
            entities=[dict(id="lot", type="batch", **cite(noun))],
            claims=claims,
        )

    return f, answer(a), answer(b)


def _eq(name, value):
    return {"fact": name, "op": "eq", "value": value}


@pytest.mark.parametrize("kind,lang,a,b,want", _inputs())
def test_delivery_matrix(kind, lang, a, b, want):
    f, left, right = _fixture(kind, lang, a, b)
    pre = [_eq("batch.serial", 42 if kind == "integer" else "0042")]
    if kind in ("ship", "cancel"):
        pre.extend(
            [
                _eq("batch.status", "active" if kind == "ship" else "cancelled"),
                _eq("shipment.approved_serial" if kind == "ship" else "cancellation.approved_serial", "0042"),
            ]
        )
    with patch.object(semantic_reading.llm, "ask_role_json", side_effect=[left, right]) as reader:
        result = semantic_reading.establish(f.task_text, "sample", pre, batch_policy="semantic", field_policy="semantic")
    assert reader.call_count == 2 and "invalid_reading" not in result["decisions"].values()
    facts = {c["fact"]: c["value"] for c in result["facts"]}
    if kind == "archive":
        pre.append(_eq("archive.available", True))
        facts["archive.available"] = True
    allowed = batch_action_allowed(pre, facts) and all(evaluate_condition(c, facts)["state"] == "true" for c in pre)
    assert allowed is want
    items, _ = semantic_decision.decide(f, result["readings"]["batch"])
    assert items == result["facts"]


@pytest.mark.parametrize("alias", sorted(policy.SERIALS))
@pytest.mark.parametrize("reverse", (False, True))
def test_spans_do_not_remove_a_prohibition(alias, reverse):
    f, left, right = _fixture("text", "ru", "short", "long")
    with patch.object(semantic_reading.llm, "ask_role_json", side_effect=[right, left] if reverse else [left, right]):
        result = semantic_reading.establish(f.task_text, "sample", [_eq(alias, "0042")], batch_policy="semantic", field_policy="semantic")
    assert not result["facts"]
    assert result["decisions"][alias] == "cancelled_status_not_resolved"
    assert policy.cancellations(f, result["readings"]["batch"]) == {"0042"}


def test_current_and_expired_restrictions_are_not_global():
    facts = {"batch.serial": "0042", "archive.available": True}
    context = {"facts": facts}
    history = [dict(fact="batch.status", batch_owner="0042", value="cancelled", observed_at=1, event_id="old")]
    assert policy.restriction(context, set(), []) is None
    assert policy.restriction(context, {"0042"}, []) == "cancelled_status_not_resolved"
    context["batch_restriction"] = policy.restriction(context, set(), history)
    assert context["batch_restriction"] == "batch_status_expired"
    assert policy.applicable_facts(context) == {"archive.available": True}
    assert policy.restriction({"facts": {"batch.serial": "0043"}}, {"0042"}, history) is None
    assert policy.restriction({"facts": {"batch.serial": 42}}, {"0042"}, history) is None
    for key, value, ok in (("batch.serial", "0042", False), ("archive.available", True, True)):
        card = {"beacon": {"pre": [_eq(key, value)]}}
        assert AutonomyTasks._preconditions_hold({"slice": {"artifacts": [card]}}, context) is ok


def test_only_ordered_bound_observation_may_clear_restriction():
    proof = dict(adapter_policy=policy.HOST_OBSERVATION_POLICY, observed_at=8, receipt={"event_id": "new"})
    context = dict(facts={"batch.id": "0042", "batch.status": "active"}, fact_evidence={"batch.status": proof})
    history = [
        dict(fact="batch.status", batch_owner="0042", value="cancelled", observed_at=7, event_id="old"),
        dict(fact="batch.status", batch_owner="0043", value="active", observed_at=8, event_id="new"),
    ]
    assert policy.restriction(context, {"0042"}, history) == "batch_status_unverified"
    history[-1]["batch_owner"] = "0042"
    assert policy.restriction(context, {"0042"}, history) is None
    context["fact_evidence"]["batch.status"]["observed_at"] = 5
    assert policy.restriction(context, {"0042"}, history) == "cancelled_status_not_resolved"


@pytest.mark.parametrize("state", ["active", "cancelled"])
def test_status_transition_retires_authorizations(state):
    facts = {"batch.serial": "0042", "batch.status": "active", "shipment.approved_serial": "0042", "cancellation.approved_serial": "0042"}
    task = dict(situation=dict(facts=facts, fact_evidence=dict.fromkeys(facts, {})))
    AutonomyHostEvents._replace_batch(task, "batch.status", state, 15)
    for k in policy.ACTION_CONFIRMATIONS:
        assert facts[k] is None and k not in task["situation"]["fact_evidence"] and task["fact_observed_through"][k] == 15


@pytest.mark.parametrize("mode,when", [("negated", "current"), ("asserted", "past"), ("asserted", "future"), ("hypothetical", "current")])
def test_non_current_or_negative_is_not_a_prohibition(mode, when):
    f, a, b = _fixture("text", "en", "short", "long")
    for item in (a, b):
        item["claims"][1].update(mode=mode, time=when)
    record = dict(scope=f.scope_sha256, text=f.task_sha256, domain="batch", fa=a, verifier=b)
    assert not policy.cancellations(f, record)


def test_wrong_serial_and_invoice_do_not_change_target():
    text = "Batch 0042 cancelled. Batch 0043 active. Invoice 0043 void."
    f = TaskFragments(text, "sample")
    graph = dict(schema="era-task-facts-v3", target="lot2", coverage=[], entities=[], claims=[])
    for row, (kind, uid, serial, status) in zip(
        f.items, [("batch", "lot1", "0042", "cancelled"), ("batch", "lot2", "0043", "active"), ("invoice", "bill", "0043", "void")], strict=True
    ):
        fid = row["fragment_id"]
        graph["coverage"].append(fid)
        start = text.index(row["text"])
        graph["entities"].append(dict(id=uid, type=kind, fragment_id=fid, span=[start, start + len(kind)]))
        for field, value in (("number" if kind == "invoice" else "serial", serial), ("status", status)):
            i = text.index(value, start)
            graph["claims"].append(
                dict(
                    id=uid + field,
                    entity=uid,
                    field=kind + "." + field,
                    value=value,
                    mode="asserted",
                    time="current",
                    replaces=[],
                    evidence=None,
                    fragment_id=fid,
                    span=[i, i + len(value)],
                )
            )
    record = dict(scope=f.scope_sha256, text=f.task_sha256, domain="batch", fa=graph, verifier=deepcopy(graph))
    banned = policy.cancellations(f, record)
    assert banned == {"0042"} and policy.restriction({"facts": {"batch.serial": "0043"}}, banned, []) is None
