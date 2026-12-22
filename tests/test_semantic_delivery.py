"""Independent fact interpretation, combined constraints and replay controls."""

from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from era.core import semantic_decision
from era.core.situation_fragments import TaskFragments
from era.experience import semantic_reading
from era.experience.beacon import batch_action_allowed, evaluate_condition
from era.hosts.autonomy_host_events import AutonomyHostEvents
from .test_entity_preview import _graph


def _pre(key="batch.serial", value="0042"):
    return {"fact": key, "op": "eq", "value": value}


def _establish(f, responses, pre=None, policy="semantic"):
    with patch("era.experience.semantic_reading.llm.ask_role_json", side_effect=responses) as ask:
        result = semantic_reading.establish(f.task_text, "isolated", pre or [_pre()], batch_policy=policy, field_policy="semantic")
    return result, ask


def _values(result):
    return {entry["fact"]: entry["value"] for entry in result["facts"]}


def test_readers_have_no_target_predicates_or_previous_completion():
    f, answer = _graph()
    second = deepcopy(answer)
    second["claims"][0]["id"] = "newid"
    result, ask = _establish(f, [answer, second], [_pre(value="unseen"), _pre(value="gather")])
    assert [c.args[0] for c in ask.call_args_list] == ["fa", "verifier"]
    a, b = ask.call_args_list
    assert a.args[2] != b.args[2] and a.args[3] == b.args[3]
    assert set(json.loads(a.args[3])) == {"fields", "dictionary", "fragments"}
    assert "unseen" not in a.args[3] and "gather" not in b.args[3]
    assert _values(result) == {"batch.serial": "0042", "batch.status": "active"}
    assert all(c.kwargs["repair_json"] is False for c in ask.call_args_list)


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("problem", ["missing", "partial", "revoked", "alternative", "wrong_target"])
def test_disagreement_never_falls_back_to_language_rules(problem, first):
    f, a = _graph()
    b = deepcopy(a)
    if problem == "missing":
        b["claims"].pop(0)
    elif problem == "partial":
        b["claims"][0]["span"][1] -= 1
    elif problem == "revoked":
        b["claims"][0]["mode"] = "revoked"
    elif problem == "alternative":
        b["claims"][1]["value"] = "cancelled"
    else:
        b["target"] = None
    result, ask = _establish(f, [a, b] if first else [b, a])
    assert not _values(result) and ask.call_count == 2
    assert result["decisions"]["batch.serial"] in ("independent_readings_disagree", "invalid_reading")


def test_independent_reading_bound_to_task_answer_and_type():
    f, a = _graph()
    result, _ = _establish(f, [a, a])
    entry = next(x for x in result["facts"] if x["fact"] == "batch.serial")
    key, source, value = entry["fact"], entry["source"], entry["value"]
    link = semantic_decision.binding(source, value)
    assert semantic_decision.verify(f, source, value, key, result, link)
    for wrong in (TaskFragments(f.task_text, "other"), TaskFragments(f.task_text + " Changed.", "isolated")):
        assert not semantic_decision.verify(wrong, source, value, key, result, link)
    assert not semantic_decision.verify(f, source, 42, key, result, link)
    assert not semantic_decision.verify(f, source, value, "batch.number", result, link)
    modified = deepcopy(result)
    modified["readings"]["batch"]["verifier"]["claims"].pop()
    assert not semantic_decision.verify(f, source, value, key, modified, link)


@pytest.mark.parametrize("name", ["shipment.approved_serial", "cancellation.approved_serial", "service.online", "unknown.custom_parameter"])
def test_runtime_or_unmapped_fact_never_enters_model_prompt(name):
    f, _ = _graph()
    result, ask = _establish(f, [], [_pre(name, True)])
    assert not result["facts"] and result["decisions"][name] == "host_required"
    ask.assert_not_called()


def test_numeric_identifier_must_preserve_leading_zeros_and_type():
    f, a = _graph()
    result, _ = _establish(f, [a, a], [_pre(value=42)])
    assert "batch.serial" not in _values(result)
    assert result["decisions"]["batch.serial"] == "identifier_not_representable"


def test_current_number_cannot_hide_a_cancellation():
    f, a = _graph("cancelled")
    result, _ = _establish(f, [a, a])
    facts = _values(result)
    assert evaluate_condition(_pre(), facts)["state"] == "true"
    assert not batch_action_allowed([_pre()], facts)


@pytest.mark.parametrize("kind,status", [("shipment", "active"), ("cancellation", "cancelled")])
def test_action_has_a_separate_signed_target_and_current_state(kind, status):
    permit = kind + ".approved_serial"
    facts = {"batch.serial": "0042", "batch.status": status, permit: "0042"}
    pre = [_pre(k, v) for k, v in facts.items()]
    assert batch_action_allowed(pre, facts)
    assert not batch_action_allowed(pre, dict(facts, **{permit: 42}))
    assert not batch_action_allowed(pre, dict(facts, **{permit: "0041"}))
    assert not batch_action_allowed(pre, dict(facts, **{"batch.id": "0001"}))
    assert not batch_action_allowed(pre, dict(facts, **{"batch.status": "cancelled" if status == "active" else "active"}))
    assert not batch_action_allowed([pre[0], pre[2]], facts)
    task = {"situation": {"facts": facts, "fact_evidence": dict.fromkeys(facts, {})}}
    AutonomyHostEvents._replace_batch(task, "batch.serial", "0010", 3)
    assert facts[permit] is None and facts["batch.status"] is None
    assert permit not in task["situation"]["fact_evidence"]
    assert task["fact_observed_through"][permit] == 3


def test_strict_host_policy_uses_no_text_for_batch():
    f, _ = _graph()
    result, ask = _establish(f, [], policy="host")
    assert result["decisions"] == {"batch.serial": "host_required"}
    ask.assert_not_called()
