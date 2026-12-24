"""Replay a field interview across owner restarts on a real isolated store."""

from copy import deepcopy
import json
import time

import pytest

from era.core.decision_policy import decision_mode
from era.experience import experience_intake as intake
from era.models.codex_schema import check_local
from era.models.model_role_transport import active_role
from tests import test_network_receipt_recovery as lab
from tests.test_interview_constraints import verdict

pytest_plugins = ["tests.test_interview_constraints"]
from tests.test_network_receipt_recovery import profile as profile

pytestmark = lab.pytestmark


def _parcel():
    return dict(
        type="check", status="observed_success", goal="Inspect shipment", action="Read the parcel label", result="A label matches", limits="Only a new parcel"
    )


def test_legacy_missing_then_unclear_then_ready(interview):
    # Legacy soft is a low-level compatibility policy, unavailable to network owners.
    task, args, replies, calls = interview
    item = _parcel()
    args["journal"] = "A label matches"
    args["positive_experience"]["items"] = [item]
    followup = verdict({"check": "unclear"})
    followup["items"][0]["check"]["question"] = "Which parcel label was compared to the receipt?"
    replies.extend([verdict({"when": "missing", "check": "missing", "evidence": "missing"}), followup, verdict({})])
    with decision_mode("soft"):
        first = intake.review(task, **args)
        assert {q["field"] for q in first["questions"]} == {"when", "check", "evidence"}
        history = [dict(first, previous_experience=deepcopy(args["positive_experience"]))]
        item.update(when="Parcel received", check="Looked good", evidence="A label matches")
        second = intake.review(task, **args, previous=history)
        assert second["round"] == 2 and second["state"] == "clarification_required"
        assert second["questions"] == [dict(item=0, field="check", **followup["items"][0]["check"])]
        history.append(dict(second, previous_experience=deepcopy(args["positive_experience"])))
        item["check"] = "Compared the parcel label to the receipt"
        done = intake.review(task, **args, previous=history)
    assert done["state"] == "ready" and not done["questions"] and not replies
    assert len(calls) == 3 and calls[-1]["previous"] == history


@pytest.mark.parametrize("accepted", [False, True], ids=["unclear", "verified-check"])
def test_bastion_missing_then_final_decision_across_restart(request, monkeypatch, accepted):
    create, _, local = request.getfixturevalue("profile")
    before = local.complete
    seen = []

    def respond(req, **kw):
        system, user = [v["content"] for v in req["messages"][:2]]
        schema = (req.get("response_format") or {}).get("json_schema", {})
        if system.startswith("ERA_EXPERIENCE_") or schema.get("name") == "era_strict_decision_v1":
            seen.append(json.loads(user.split("\n\nERA_WORKER_CONTEXT_V1")[0]))
        if schema.get("name") != "era_strict_decision_v1":
            return before(req, **kw)
        assert active_role.get() == "fa" and kw["is_active"]() and time.time() < kw["deadline"]
        local.counts += 1
        decision = dict(
            item=0,
            decision="accept" if accepted else "reject",
            reason="observed" if accepted else "unsupported",
            basis="Compared against the receipt." if accepted else "The comparison is unspecified.",
            quote="A label matches" if accepted else "",
            relation="none",
            compared=[],
        )
        answer = dict(decisions=[decision])
        check_local(answer, schema["schema"])
        return dict(
            choices=[dict(message=dict(role="assistant", content=json.dumps(answer)), finish_reason="stop")],
            usage=dict(prompt_tokens=30, completion_tokens=25),
            _era_transport=dict(backend="openrouter", model=req["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
        )

    monkeypatch.setattr(local, "complete", respond)
    owner = create()
    owner.owner.config["collect_experience"] = True
    scope = dict(namespace="team", session="worker", task="test")
    opening = dict(scope, action="open", text="Inspect the parcel", class_hint="dispatch", deadline=time.time() + 540)
    spec = owner.dispatch("client", opening)["experience_request"]
    assert "parcel" in spec["guidance"]["check"] and len(spec["guidance"]) == 9
    assert owner.dispatch("client", opening)["experience_request"] == spec
    owner.dispatch("client", dict(scope, action="query"))
    item = _parcel()
    draft = dict(context_id=spec["context_id"], items=[item])
    msg = dict(scope, action="report", operation="pub", outcome="success", journal="A label matches", result="ok", positive_experience=draft)
    turn = owner.dispatch("client", msg)
    assert turn["state"] == "clarification_required" and {q["field"] for q in turn["questions"]} == {"when", "check", "evidence"}
    assert owner.db.execute("SELECT COUNT(*) FROM network_publications").fetchone()[0] == 0
    count = local.counts
    owner = create()
    assert owner.dispatch("client", msg) == turn and local.counts == count
    item.update(when="Parcel received", check="Looked good", evidence="A label matches")
    with pytest.raises(lab.RequestError, match="clarification_mismatch"):
        owner.dispatch("client", dict(msg, clarification_id="wrong"))
    msg["clarification_id"] = turn["clarification_id"]
    if accepted:
        item["check"] = "Compared the parcel label to the receipt"
    with pytest.raises(lab.RequestError, match="history_mismatch"):
        owner.dispatch("client", dict(msg, journal="other"))
    assert local.counts == count
    final = owner.dispatch("client", msg)
    assert final["state"] == "completed" and len(final["admitted"]) == int(accepted)
    expected = dict(item=0, decision="accept" if accepted else "reject", reason="observed" if accepted else "unsupported")
    assert final["fa_decisions"] == [expected] and not final.get("questions")
    if accepted:
        assert not final["candidates"][0]["panel_called"]
    else:
        assert not final["candidates"]
    assert len(seen) == 3 and seen[-1]["round"] == 2 and len(seen[-1]["previous"]) == 1
    assert seen[-1]["previous"][0]["questions"] == turn["questions"]
    assert seen[-1]["positive_experience"] == draft
    assert owner.db.execute("SELECT COUNT(*) FROM network_publications").fetchone()[0] == 1
    count = local.counts
    reopened = create()
    assert reopened.dispatch("client", msg) == final
    assert reopened.dispatch("client", dict(namespace="team", action="receipt", operation="pub")) == final
    assert local.counts == count


def test_explicit_withdrawal(request):
    create, _, _ = request.getfixturevalue("profile")
    owner = create()
    owner.owner.config["collect_experience"] = True
    scope = lab._task(owner, "withdraw")
    m = lab._report(scope, n=1)
    pending = owner.dispatch("client", m)
    assert pending["state"] == "clarification_required"
    m.pop("experience_candidates")
    m.update(clarification_id=pending["clarification_id"], positive_experience=dict(context_id=pending["context_id"], items=[]))
    result = owner.dispatch("client", m)
    assert result["state"] == "completed" and not result["admitted"]


@pytest.mark.parametrize("offer", [True, False])
def test_new_process_before_empty_first_report(request, monkeypatch, offer):
    from era.hosts import autonomy_core

    create, _, local = request.getfixturevalue("profile")
    initial = local.complete
    prompts = []

    def respond(req, **kw):
        raw = initial(req, **kw)
        system, user = [v["content"] for v in req["messages"][:2]]
        if system.startswith("ERA_EXPERIENCE_INTAKE_V1"):
            prompts.append(json.loads(user))
            if not offer:
                raw["choices"][0]["message"]["content"] = '{"items":[]}'
        return raw

    monkeypatch.setattr(local, "complete", respond)
    owner = create()
    owner.owner.config["collect_experience"] = True
    scope = dict(namespace="team", session="worker", task="two-process")
    spec = owner.dispatch("client", dict(scope, action="open", text="Inspect the parcel", class_hint="dispatch", deadline=time.time() + 540))[
        "experience_request"
    ]
    owner.dispatch("client", dict(scope, action="query"))
    monkeypatch.setattr(autonomy_core, "PROCESS_OWNER", "second-process")
    owner = create()
    assert owner.db.execute("SELECT state FROM tasks").fetchone()[0] == "recovery_required"
    msg = dict(
        scope,
        action="report",
        operation="pub",
        outcome="failure",
        journal="The label was readable.",
        result="unfinished",
        positive_experience=dict(context_id=spec["context_id"], items=[]),
    )
    turn = owner.dispatch("client", msg)
    assert len(prompts) == 1 and prompts[0]["discover_optional"]
    if offer:
        assert turn["state"] == "clarification_required" and {q["field"] for q in turn["questions"]} == set(spec["required_per_item"])
        assert owner.dispatch("client", msg) == turn
        turn = owner.dispatch("client", dict(msg, clarification_id=turn["clarification_id"]))
    assert turn["state"] == "completed" and not turn["admitted"] and len(prompts) == 1
