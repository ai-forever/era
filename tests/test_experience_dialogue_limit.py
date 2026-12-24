"""Bound Bastion author interviews without turning silence into evidence."""

import json
from copy import deepcopy

import pytest

from era.core.decision_policy import decision_mode
from era.experience import experience_intake as intake, fact_intake
from era.hosts import fact_pending
from era.hosts.review_response import revise_report
from tests import test_neutral_write_review as neutral
from tests import test_signed_step_recovery as lab
from tests.test_interview_constraints import verdict

pytest_plugins = ["tests.test_interview_constraints"]


profile = lab.profile


def _binary(accept=False):
    return dict(
        decisions=[
            dict(
                item=0,
                decision="accept" if accept else "reject",
                reason="observed" if accept else "unsupported",
                quote="Compared weekly sums" if accept else "",
                relation="none",
                compared=[],
                basis="The recorded comparison covers the week." if accept else "There is no independent check.",
            )
        ]
    )


@pytest.mark.parametrize("word", ["Не могу ответить.", "НЕ ЗНАЮ!", "unknown", "I cannot answer", "Нет новых данных"])
def test_control_replies_cannot_overwrite_a_field(word):
    item = dict(type="procedure", action="Read the scale", check="Read twice", limits="This scale only")
    draft = dict(journal="The scale showed 40 kg", positive_experience=dict(context_id="ctx", items=[item]))
    original = deepcopy(draft)
    prompt = dict(state="clarification_required", clarification_id="cid", questions=[dict(item=0, field="action", also_required=[dict(field="limits")])])
    with decision_mode("bastion"):
        post, trace = revise_report(draft, prompt, [dict(item=0, field="action", text=word)], locked_actions={0: item["action"]})
        assert post == dict(original, clarification_id="cid", clarification_answer="unknown")
        assert original == draft and {r["state"] for r in trace["fields"]} == {"unknown"}
        revised, _ = revise_report(draft, prompt, [dict(item=0, field="limits", text=word + " Scale 17 only.")])
        assert "clarification_answer" not in revised and revised["positive_experience"]["items"][0]["limits"].endswith("17 only.")


@pytest.mark.parametrize("accepted", [False, True])
def test_refresh_cannot_request_a_third_batch(interview, monkeypatch, accepted):
    task, args, outputs, calls = interview
    # Exercise the branch taken while new independent origin evidence arrives.
    # ACKs do not themselves count as a new question.
    with decision_mode("bastion"):
        outputs.append(verdict({"check": "unclear", "limits": "unclear"}))
        first = intake.review(task, **args)
        assert len(first["questions"]) == 2
        history = [dict(first, previous_experience=deepcopy(args["positive_experience"]))]
        monkeypatch.setattr(fact_intake, "evidence_changed", lambda *a: True)
        outputs.append(verdict({"when": "unclear"}))
        second = intake.review(task, **args, previous=history, evidence_context={"0": {}})
        assert second["state"] == "clarification_required" and second["questions"]
        history.append(dict(second, previous_experience=deepcopy(args["positive_experience"])))

        def choose(role, tier, system, user, **kwargs):
            assert role == "fa" and kwargs["response_format"]["json_schema"]["name"] == "era_strict_decision_v1"
            calls.append(json.loads(user))
            return _binary(accepted)

        monkeypatch.setattr(intake.llm, "ask_role_json", choose)
        done = intake.review(task, **args, previous=history, evidence_context={"0": {}})
        assert len(calls) == 3 and "final_review" in calls[-1]
        assert not done["questions"] and not done.get("unresolved") and not done.get("no_additional_input")
        assert done["final_decisions"][0]["decision"] == ("accept" if accepted else "reject")


class TestStoredDialogue:
    pytestmark = lab.pytestmark

    @pytest.mark.parametrize("word", ["не могу ответить", "I can't answer", "нет информации"])
    def test_explicit_control_finishes_once(self, profile, monkeypatch, word):
        net, report, seen = neutral._interview(profile, monkeypatch, detail=False)
        report["clarification_answer"] = word
        receipt = net.dispatch("client", report)
        assert receipt["state"] == "completed" and not receipt["admitted"]
        assert receipt["fa_decisions"][0]["decision"] == "reject"
        assert not fact_pending.entries(net)
        assert lab._owner(profile[0]).dispatch("client", report) == receipt
        assert seen == [False, True]

    def test_latest_fact_ack_is_terminal_after_restart(self, profile, monkeypatch):
        net, report, seen = neutral._interview(profile, monkeypatch, detail=False)
        report.pop("clarification_answer")
        ack = net.dispatch("client", report)
        assert ack["state"] == "clarification_required" and "unresolved" in ack
        assert net.dispatch("client", report) == ack and seen == [False]
        net = lab._owner(profile[0])
        same = dict(report, clarification_id=ack["clarification_id"])
        receipt = net.dispatch("client", same)
        assert not fact_pending.entries(net)
        assert receipt["state"] == "completed" and not receipt["admitted"]
        assert receipt["fa_decisions"][0]["decision"] == "reject"
        assert net.dispatch("client", same) == receipt
        assert seen == [False, True]

    @pytest.mark.parametrize("reason,explicit", [("unclear", False), ("negative", True)])
    def test_empty_procedure_reply_goes_to_fa(self, profile, monkeypatch, reason, explicit):
        create, _, model = profile
        net = lab._owner(create)
        scope, opened, _, _ = lab._open(net, "check")
        original = model.complete
        calls = []

        def provide(request, **kwargs):
            schema = (request.get("response_format") or {}).get("json_schema", {}).get("name")
            if schema not in ("era_experience_intake_v1", "era_strict_decision_v1"):
                return original(request, **kwargs)
            data = json.loads(request["messages"][1]["content"].split("\n\nERA_WORKER_CONTEXT_V1")[0])
            calls.append(schema)
            if schema == "era_experience_intake_v1":
                answer = verdict({"check": reason})
            else:
                assert data["final_review"] and len(data["previous"]) == 1
                answer = _binary(False)
            output = original(dict(request, messages=[{"content": "[СБОРКА]"}, {"content": ""}]), **kwargs)
            output["choices"][0]["message"]["content"] = json.dumps(answer)
            return output

        monkeypatch.setattr(model, "complete", provide)
        item = dict(
            type="procedure",
            status="observed_success",
            goal="Verify total",
            when="During the audit",
            action="Read ledger",
            result="Totals match",
            check="Compare both sums",
            limits="This week",
            evidence="Compared weekly sums",
        )
        report = dict(
            scope,
            action="report",
            operation="check1",
            outcome="success",
            journal="Compared weekly sums",
            result="Done",
            positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[item]),
        )
        first = net.dispatch("client", report)
        assert first["state"] == "clarification_required" and "clarification_answer" in first["instructions"]
        assert net.dispatch("client", report) == first
        answer = dict(report, clarification_id=first["clarification_id"])
        if explicit:
            answer["clarification_answer"] = "unknown"
        receipt = net.dispatch("client", answer)
        assert receipt["state"] == "completed" and not receipt["admitted"] and not receipt["candidates"]
        assert receipt["fa_decisions"][0]["decision"] == "reject"
        assert net.dispatch("client", answer) == receipt
        assert lab._owner(create).dispatch("client", answer) == receipt
        assert calls == ["era_experience_intake_v1", "era_strict_decision_v1"]
