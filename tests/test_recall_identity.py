"""Regression cases for identity, publication and non-executable recall."""

import os
import sys
import time

import pytest

from era.experience import worker_context
from era.foundation import runtime, worker_frame
from era.foundation.callcontext import CallContext, LLMAdmissionError
from era.foundation.config import ST_MINORITY, ST_VERIFIED
from era.hosts.recall_advice import eligible, observation
from era.hosts.standalone_setup import resource_policy
from tests.test_network_receipt_recovery import _report, _task, profile as profile


@pytest.mark.parametrize("size", [63, 64, 65, 72, 128, 129, 256])
def test_session_anchors(size):
    identities = []
    for end in "ab":
        sid = "s" * (size - 1) + end
        token = runtime.set_caller(dict(session=sid, project=sid))
        try:
            with worker_context.admission_scope("test", None, None):
                worker = worker_frame.current()["worker_id"]
                identities.append(worker)
            with worker_context.task_scope(dict(session_id=sid, project_id=sid), dict(task_id="test", agent_id="fa")):
                assert worker == worker_frame.current()["worker_id"]
        finally:
            runtime.reset_caller(token)
    assert len(set(identities)) == 2


def test_budget():
    for opts, expected in (({}, True), ({"max_tokens": 200000}, False), ({"max_tokens": None, "max_calls": None}, True)):
        limits = resource_policy(65536, **opts)
        limits.pop("recall_advice")
        context = CallContext(deadline=time.monotonic() + 2, **limits)
        context.admit("first", 77872)
        if expected:
            context.admit("next", 126867)
        else:
            with pytest.raises(LLMAdmissionError):
                context.admit("next", 126867)
    assert resource_policy(4096, max_calls=None)["max_calls"] == sys.maxsize
    for v in (0, -1, False, "off"):
        with pytest.raises(ValueError):
            resource_policy(1024, max_tokens=v)


def test_advisory_guards():
    ref = dict(id="id", version=2)
    card = dict(**ref, body="Use the local cart.", status=ST_VERIFIED)
    assert observation(ref, card)["executable"] is False
    for changed in (dict(version=3), dict(retired=True), dict(status=ST_MINORITY), dict(warning="conflict")):
        assert observation(ref, {**card, **changed}) is None
    envelope = dict(text="T")
    assert eligible(dict(artifacts=[]), envelope, None)
    assert not eligible(dict(artifacts=[]), envelope, "other")
    assert not eligible(dict(artifacts=[]), dict(text="T", eligible_versions={}), None)
    for reason in ("constraints", "sources", "action", "coverage"):
        err = dict(stage="situation_encoding", error_code="independent_readings_disagree", disagreement_fields=[reason])
        assert not eligible(dict(artifacts=[], availability=err), envelope, None)


@pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="needs a separate cluster")
def test_repeated_task_advice_only(request):
    create, _, transport = request.getfixturevalue("profile")
    owner = create()
    owner.owner.config["recall_advice"] = True
    receipt = owner.dispatch("client", _report(_task(owner, "donor"), "success", 1))
    assert receipt["admitted"]
    transport.plan = {"goal": "unrelated"}
    for index, text in enumerate(("Prepare an audit", "Other instruction")):
        scope = {"namespace": "team", "session": "second", "task": f"reader{index}"}
        owner.dispatch("client", dict(scope, action="open", text=text, deadline=time.time() + 540, class_hint="dispatch"))
        query = dict(scope, action="query")
        delivery = owner.dispatch("client", query)
        assert not delivery["artifacts"]
        assert owner.dispatch("client", query) == delivery
        if index == 0:
            advice = delivery["advisories"]
            assert [(r["id"], r["version"]) for r in advice] == [(r["id"], r["version"]) for r in receipt["admitted"]]
            assert not advice[0]["executable"] and not delivery["ready_to_execute"]
            assert not delivery.get("execution_plan")
        else:
            assert not delivery["advisories"]
        owner.dispatch("client", dict(scope, action="close"))
