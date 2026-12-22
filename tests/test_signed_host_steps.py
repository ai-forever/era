"""Host-signed step observations and worker reports have independent provenance."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from era.experience import host_steps, judges, worker_context
from era.foundation import worker_frame
from era.hosts.host_signing import sign_host_event
from tests import test_network_receipt_recovery as lab

profile = lab.profile
TASK = dict(task_id="tsk_example", agent_id="agn_example", borrow_id="brw_example")
SESSION = dict(project_id="proj-example", session_id="sid-example")
STEP = dict(step=3, operation="GET /amazon/cart", status=200, shape="dict", nonempty=True)


def test_summary_is_compact_and_bound_to_borrow():
    sample = dict(STEP)
    summary = host_steps.summarize(TASK, [sample, dict(sample), dict(sample, step=4, status=404)])
    sample["operation"] = "untrusted"
    assert summary["rows"] == [dict(STEP, count=2), dict(STEP, step=4, count=1, status=404)]
    for key in TASK:
        with pytest.raises(ValueError, match="binding_mismatch"):
            host_steps.checked({**TASK, key: "another"}, summary)
    with pytest.raises(ValueError, match="binding_mismatch"):
        host_steps.checked(TASK, dict(summary, grade=100))
    modified = deepcopy(summary)
    modified["rows"][0]["raw"] = "forbidden"
    with pytest.raises(ValueError, match="invalid_fields"):
        host_steps.checked(TASK, modified)


@pytest.mark.parametrize(
    "overrides",
    [
        {"answer": "sensitive"},
        {"score": 1},
        {"fields": ["password"]},
        {"step": True},
        {"step": 0},
        {"operation": "GET /amazon/cart?key=value"},
        {"operation": "GET /supervisor/account_passwords"},
        {"operation": "POST /app/auth/token"},
        {"operation": "GET /gmail/messages/42"},
        {"shape": "free text"},
        {"nonempty": 1},
        {"status": 99},
        {"status": True},
    ],
)
def test_unexpected_content_not_permitted(overrides):
    with pytest.raises(ValueError, match="host_steps_invalid"):
        host_steps.summarize(TASK, [{**STEP, **overrides}])


def test_claims_cannot_fill_host_steps_and_prior_votes_expire_on_change():
    claim = json.dumps({"host_steps": [STEP]})
    with worker_context.task_scope(SESSION, TASK), worker_context.report_scope(TASK, TASK["agent_id"], claim, "done"):
        assert "host_steps" not in worker_frame.current()
    frames = []
    for status in (200, 409):
        summary = host_steps.summarize(TASK, [dict(STEP, status=status)])
        with worker_context.task_scope(SESSION, dict(TASK, host_steps_v1=summary)):
            with worker_context.report_scope(TASK, TASK["agent_id"], claim, "done"):
                assert worker_frame.current()["host_steps"]["rows"][0]["status"] == status
                frames.append(worker_context.revision())
    assert len(set(frames)) == 2
    assert not worker_frame.current()


@lab.pytestmark
def test_signed_steps_reach_all_judges_without_raw_log(profile, monkeypatch):
    import time

    create, _, transport = profile
    owner = create()
    seed = owner.dispatch("client", lab._report(lab._task(owner, "seed"), n=1))
    assert seed["candidates"][0]["novelty"] == "new" and not seed["candidates"][0]["panel_called"]
    assert "votes_accept" not in seed["candidates"][0]
    scope = dict(namespace="team", session="external", task="lesson")
    opened = owner.dispatch(
        "client", dict(scope, action="open", text="Inspect a shipment", class_hint="dispatch", done_criteria="Check the shipment", deadline=time.time() + 540)
    )
    delivery = owner.dispatch("client", dict(scope, action="query"))
    task = dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=delivery["borrow_id"])
    observation = host_steps.summarize(task, [STEP, STEP])
    body = dict(opened["observation_scope"], event_id="step-proof", observation=observation)
    owner = create()  # Deliberately reopen between retrieval and the worker's report.
    local = owner.owner
    signed = sign_host_event(local.host_key_path, body)
    with pytest.raises(PermissionError, match="signature_invalid"):
        local.accept_host_event(dict(signed, signature="invalid"))
    with pytest.raises(ValueError, match="binding_mismatch"):
        other = host_steps.summarize(dict(task, borrow_id="other"), [STEP])
        local.accept_host_event(sign_host_event(local.host_key_path, dict(body, observation=other)))
    assert not local.accept_host_event(signed)["replayed"]
    assert local.accept_host_event(signed)["replayed"]
    changed = host_steps.summarize(task, [dict(STEP, status=409)])
    with pytest.raises(ValueError, match="already_bound"):
        local.accept_host_event(sign_host_event(local.host_key_path, dict(body, observation=changed, event_id="another")))
    complete = transport.complete
    seen = []

    def capture(request, **kw):
        system, user = [m["content"] for m in request["messages"][:2]]
        if "[JUDGE]" in system:
            (role,) = [name for name, tag in judges.JUDGE_HARNESSES.items() if tag in system]
            frame = json.loads(user.rsplit("\n", 1)[1])
            assert frame["host_steps"] == dict(source="signed_host", task_id=task["task_id"], rows=[dict(STEP, count=2)])
            assert "A label matches" in frame["worker_evidence_claims"].values()
            assert "WORKER_RAW_MARKER" not in user
            assert "host_steps" in user
            seen.append(role)
        return complete(request, **kw)

    monkeypatch.setattr(transport, "complete", capture)
    item = dict(
        type="check",
        status="observed_success",
        goal="Inspect shipment",
        when="Shipment received.",
        action="Compare the parcel label.",
        result="Labels match.",
        check="Read both identifiers.",
        limits="Only with a receipt.",
        evidence="A label matches",
    )
    report = dict(context_id=opened["experience_request"]["context_id"], items=[item])
    result = owner.dispatch(
        "client",
        dict(
            scope,
            action="report",
            operation="deliver",
            outcome="success",
            result="done",
            journal="A label matches" + "." * 400 + "WORKER_RAW_MARKER" + "." * 400,
            positive_experience=report,
        ),
    )
    assert set(seen) == set(judges.JUDGE_HARNESSES) and len(seen) == 3
    assert result["state"] == "completed" and result["candidates"][0]["votes_accept"] == 3
    assert not worker_frame.current()
