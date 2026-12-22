"""Replay a field interview across owner restarts on a real isolated store."""

import json
import time

import pytest

from tests import test_network_receipt_recovery as lab
from tests.test_network_receipt_recovery import profile as profile

pytestmark = lab.pytestmark


def test_missing_then_unclear_then_ready(request, monkeypatch):
    create, _, local = request.getfixturevalue("profile")
    before = local.complete
    seen = []

    def respond(req, **kw):
        raw = before(req, **kw)
        system, user = [v["content"] for v in req["messages"][:2]]
        if system.startswith("ERA_EXPERIENCE_"):
            data = json.loads(user.split("\n\nERA_WORKER_CONTEXT_V1")[0])
            seen.append(data)
            if data.get("round") == 2:
                target = raw["choices"][0]["message"]
                doc = json.loads(target["content"])
                doc["items"][0]["check"] = dict(reason="unclear", question="Which parcel label was compared to the receipt?")
                target["content"] = json.dumps(doc)
        return raw

    monkeypatch.setattr(local, "complete", respond)
    owner = create()
    owner.owner.config["collect_experience"] = True
    scope = dict(namespace="team", session="worker", task="test")
    opening = dict(scope, action="open", text="Inspect the parcel", class_hint="dispatch", deadline=time.time() + 540)
    spec = owner.dispatch("client", opening)["experience_request"]
    assert "parcel" in spec["guidance"]["check"] and len(spec["guidance"]) == 9
    assert owner.dispatch("client", opening)["experience_request"] == spec
    owner.dispatch("client", dict(scope, action="query"))
    item = dict(
        type="check", status="observed_success", goal="Inspect shipment", action="Read the parcel label", result="A label matches", limits="Only a new parcel"
    )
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
    next_turn = owner.dispatch("client", msg)
    assert next_turn["round"] == 2 and next_turn["questions"][0]["field"] == "check"
    assert seen[-1]["previous"][0]["questions"] == turn["questions"]
    msg["clarification_id"] = next_turn["clarification_id"]
    item["check"] = "Compared the parcel label to the receipt"
    with pytest.raises(lab.RequestError, match="history_mismatch"):
        owner.dispatch("client", dict(msg, journal="other"))
    final = owner.dispatch("client", msg)
    assert final["state"] == "completed" and len(final["admitted"]) == 1
    assert not final["candidates"][0]["panel_called"]
    assert len(seen) == 4 and len(seen[-1]["previous"]) == 2
    count = local.counts
    assert create().dispatch("client", msg) == final and local.counts == count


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
