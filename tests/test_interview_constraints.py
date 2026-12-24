"""Offline interviews, including final FA decisions before admission."""

import json
from copy import deepcopy

import pytest

from era.core import decision_policy, worker_report
from era.experience import experience_intake as intake, host_steps, worker_context
from era.foundation import worker_frame
from era.models import llm


@pytest.fixture
def interview(monkeypatch):
    session = dict(project_id="p", session_id="s")
    task = dict(task_id="t", agent_id="a", borrow_id="b", envelope=dict(text="Find the weekly total", done_criteria="Match the ledger"))
    row = dict(step=1, operation="GET /ledger/entries", status=200, shape="list", nonempty=True)
    task[host_steps.EVENT] = host_steps.summarize(task, [row])
    key = worker_report.context_id("p", "s", "t", "a")
    item = dict(
        type="check",
        status="observed_success",
        goal="Verify total",
        when="After summing entries",
        action="Read ledger",
        result="Totals match",
        check="Compare both sums",
        limits="Same week",
        evidence="Compared weekly sums",
    )
    args = dict(outcome="success", journal="Compared weekly sums, they match.", result="Matched.", positive_experience=dict(context_id=key, items=[item]))
    outputs, calls = [], []

    def ask(role, tier, system, user, **kwargs):
        assert role == "fa" and kwargs["repair_json"] is False
        fmt = llm._strict_response_format(kwargs["response_format"])
        protocol = system.splitlines()[0]
        if protocol == "ERA_SOFT_DECISION_V1":
            # The legacy prompt identifier is distinct from the stable wire schema.
            assert decision_policy.is_strict() and fmt["json_schema"]["name"] == "era_strict_decision_v1"
            assert "Do not ask further questions" in system
            schema = fmt["json_schema"]["schema"]
            assert schema["required"] == ["decisions"]
            row = schema["properties"]["decisions"]["items"]
            assert row["properties"]["decision"]["enum"] == ["accept", "reject"]
        else:
            assert fmt["json_schema"]["name"] == protocol.lower()
        assert worker_frame.current()["context_id"] == key
        data = json.loads(user)
        assert data["task"] == task["envelope"]["text"]
        assert data["host_steps"] == host_steps.for_review(task)
        calls.append(data)
        return outputs.pop(0)

    monkeypatch.setattr(llm, "ask_role_json", ask)
    with worker_context.task_scope(session, task):
        yield task, args, outputs, calls


def verdict(*items):
    return {
        "items": [
            dict(item=i, **{k: dict(reason=bad.get(k, "ok"), question=f"Clarify this {k}?" if k in bad else "") for k in intake.FIELDS})
            for i, bad in enumerate(items)
        ]
    }


def final_verdict(*votes):
    """One deterministic FA answer per current item, in current order."""
    rows = []
    for index, vote in enumerate(votes):
        assert vote in ("accept", "reject")
        accepted = vote == "accept"
        rows.append(
            dict(
                item=index,
                decision=vote,
                reason="observed" if accepted else "unsupported",
                basis="The recorded comparison covers this week." if accepted else "The record lacks a matching check.",
                quote="Compared weekly sums" if accepted else "",
                relation="none",
                compared=[],
            )
        )
    return dict(decisions=rows)


def test_dynamic_request_and_full_recheck(interview):
    task, args, replies, calls = interview
    prompts = {k: "What applies to this week's " + k + "?" for k in intake.FIELDS}
    replies.extend([{}, dict(guidance=prompts), verdict({"limits": "unclear"}), final_verdict("accept")])
    spec = intake.request(task)
    assert spec["guidance"] == prompts and "correction" in calls[1]
    prior = deepcopy(args["positive_experience"])
    question = intake.review(task, **args, experience_request=spec)
    assert question["state"] == "clarification_required"
    assert question["questions"] == [dict(field="limits", reason="unclear", question="Clarify this limits?", item=0)]
    args["positive_experience"]["items"][0]["limits"] = "One calendar week in a single time zone"
    history = [dict(question, previous_experience=prior)]
    done = intake.review(task, **args, previous=history, experience_request=spec)
    assert done["round"] == 2 and done["state"] == "ready" and done["questions"] == []
    assert calls[-1]["previous"] == history and calls[-1]["contract"] == spec
    assert calls[-1]["journal"] == args["journal"] and calls[-1]["positive_experience"] == args["positive_experience"]
    assert done["report_sha256"] != question["report_sha256"]
    assert done["final_decisions"] == [dict(item=0, decision="accept", reason="observed")]
    assert len(calls) == 4 and not replies
    history[0]["questions"].clear()
    with pytest.raises(ValueError, match="history_mismatch"):
        intake.review(task, **args, previous=history)


@pytest.mark.parametrize("field", intake.FIELDS)
def test_missing_field_cannot_be_waived(interview, field):
    task, args, replies, calls = interview
    del args["positive_experience"]["items"][0][field]
    replies.extend([verdict({}), verdict({field: "missing"})])
    result = intake.review(task, **args)
    assert len(calls) == 2 and calls[1]["required_issues"] == [{field: "missing"}]
    assert result["state"] == "clarification_required" and result["questions"][0]["field"] == field


def test_bad_quote_and_blank_fields_all_asked_together(interview):
    task, args, replies, calls = interview
    args["positive_experience"]["items"][0].update(action="   ", goal=None, evidence="Not in the journal")
    untouched = deepcopy(args)
    replies.append(verdict({"goal": "missing", "action": "missing", "evidence": "unsupported"}))
    result = intake.review(task, **args)
    assert result["state"] == "clarification_required" and args == untouched
    assert {q["field"] for q in result["questions"]} == {"goal", "action", "evidence"}


def test_withdraw_negative_and_decline(interview):
    task, args, replies, calls = interview
    items = args["positive_experience"]["items"]
    items.insert(0, dict(items[0], status="failed"))
    replies.extend([verdict({"status": "negative"}, {}), final_verdict("accept")])
    first = intake.review(task, **args)
    assert first["state"] == "rejected"
    history = [dict(first, previous_experience=deepcopy(args["positive_experience"]))]
    del items[0]
    retained = intake.review(task, **args, previous=history)
    assert retained["state"] == "ready" and retained["questions"] == []
    assert retained["final_decisions"] == [dict(item=0, decision="accept", reason="observed")]
    assert calls[-1]["positive_experience"]["items"] == items
    items.clear()
    assert intake.review(task, **args, previous=history)["state"] == "declined"
    assert len(calls) == 2


@pytest.mark.parametrize("field", ["check", "evidence"])
def test_bastion_unknown_cannot_waive_a_missing_field(interview, field):
    task, args, replies, calls = interview
    del args["positive_experience"]["items"][0][field]
    untouched = deepcopy(args)
    replies.extend([verdict({field: "missing"}), final_verdict("accept"), final_verdict("reject")])
    with decision_policy.decision_mode("bastion"):
        first = intake.review(task, **args)
        history = [dict(first, previous_experience=deepcopy(args["positive_experience"]))]
        done = intake.review(task, **args, previous=history, no_additional_input=True)
    assert done["state"] == "rejected" and done["no_additional_input"] is True
    assert done["final_decisions"] == [dict(item=0, decision="reject", reason="unsupported")]
    assert done["questions"] == [] and not done.get("unresolved")
    assert len(calls) == 3 and not replies and args == untouched
    assert calls[1]["required_issues"] == [{field: "missing"}] and "final_review" in calls[1]
    assert "correction" not in calls[1] and "correction" in calls[2]


def test_reject_semantic_negative_despite_formal_status(interview):
    task, args, replies, _ = interview
    args["positive_experience"]["items"][0]["result"] = "The check failed"
    replies.append(verdict({"result": "negative"}))
    assert intake.review(task, **args)["state"] == "rejected"


@pytest.mark.parametrize("bad", [{"items": []}, verdict({"goal": "invalid"}), {"items": [{"item": 0}]}, dict(verdict({}), filled="trust me")])
def test_bad_review_never_passes(interview, bad):
    task, args, replies, calls = interview
    replies.extend([bad, bad])
    with pytest.raises(ValueError, match="invalid_review"):
        intake.review(task, **args)
    assert len(calls) == 2


def test_context_and_signed_steps_cannot_be_swapped(interview):
    task, args, _, calls = interview
    with pytest.raises(ValueError, match="context_mismatch"):
        intake.review(dict(task, agent_id="foreign"), **args)
    task[host_steps.EVENT]["rows"][0]["step"] += 1
    with pytest.raises(ValueError, match="host_steps_mismatch"):
        intake.review(task, **args)
    assert not calls


def test_unbounded_owner_profile_does_not_weaken_field_review(interview):
    task, args, replies, calls = interview
    items = args["positive_experience"]["items"]
    count = worker_report.MAX_LESSONS + 1
    items[:] = [dict(items[0], goal=f"Verify weekly entry {i}") for i in range(count)]
    with pytest.raises(ValueError, match="items_limit"):
        intake.review(task, **args)
    with worker_report.unbounded():
        replies.append(verdict(*[{} for _ in items]))
        assert intake.review(task, **args)["state"] == "ready"
        assert calls[-1]["contract"]["max_items"] is None
        items[-1]["check"] = ""
        replies.append(verdict(*[{} for _ in items[:-1]], {"check": "missing"}))
        question = intake.review(task, **args)
        assert question["state"] == "clarification_required"
        assert question["questions"][0]["item"] == count - 1
    assert worker_report.lesson_limit() == worker_report.MAX_LESSONS
