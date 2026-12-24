"""A trusted WorkOrder cannot be replaced by another adapter or by an unbound dispatch."""

import json
import os
import time

import pytest

from era.experience import work_order
from era.hosts.host_signing import sign_host_event
from era.hosts.network_owner import RequestError
from tests import test_network_receipt_recovery as recovery
from tests.test_work_contract import authentic, fields

profile = recovery.profile
pytestmark = pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="Disposable PostgreSQL required")


def test_original_order_is_required_before_read_report_and_replay(profile, monkeypatch):
    create, acl, _ = profile
    deadline = time.time() + 300
    grants = json.loads(acl.read_text())
    grants["clients"]["client"]["permissions"].append("guidance")
    acl.write_text(json.dumps(grants))
    calls = []
    ask = work_order.llm.ask_role_json

    def local(*args, **kwargs):
        name = (kwargs.get("response_format") or {}).get("json_schema", {}).get("name", "")
        calls.append(name)
        if name == "era_order_read_v2":
            return authentic(*args, **kwargs)
        return ask(*args, **kwargs)

    monkeypatch.setattr(work_order.llm, "ask_role_json", local)
    net = create()

    def handle(task="count", qty=2, details="", **changes):
        return net.work_order("client", session="s", task=task, fields=fields(**changes), values=[dict(location="col", qty=qty)], details=details)

    def plain(action, **payload):
        return net.dispatch("client", dict(action=action, namespace="team", session="s", task="count", **payload))

    def wrong():
        return handle(revision=8), handle(criterion="Return the maximum."), handle(qty=3), handle(details="Other warehouse"), plain

    opening = dict(deadline=deadline, class_hint="warehouse")
    opened = handle()("open", **opening)
    key = opened["observation_scope"]["task_key"]
    net = create()
    report = dict(operation="result", outcome="success", journal="Counted units.", result="2")
    calls.clear()
    for send in wrong():
        for action in ("query", "retry_encoding", "answer_clarification", "clarify_address", "observation", "close"):
            with pytest.raises(RequestError, match="work_order_scope_changed") as exc:
                send(action, **({"recovery_id": "retry"} if action == "retry_encoding" else {}))
            assert exc.value.status == 409
    with pytest.raises(RequestError, match="work_order_scope_changed"):
        handle(qty=5)("open", **opening)
    with pytest.raises(RequestError, match="work_order_scope_changed"):
        net.owner.query(key)
    assert not calls
    assert handle()("query")["borrow_id"]
    observation = dict(event="tool_result", tool_name="manual", effect="read_only", status="completed", exit_code=0, arguments={}, output="2")
    signed = sign_host_event(net.owner.host_key_path, dict(opened["observation_scope"], event_id="stock-count", observation=observation))
    with pytest.raises(RequestError, match="work_order_scope_changed"):
        handle(qty=3)("observation", signed=signed)
    assert handle()("observation", signed=signed)["replayed"] is False
    assert net.owner.accept_host_event(signed)["replayed"] is True
    net = create()
    calls.clear()
    for send in wrong():
        with pytest.raises(RequestError, match="work_order_scope_changed"):
            send("report", **report)
    assert not calls and not net.db.execute("SELECT 1 FROM network_publications WHERE task=?", (key,)).fetchone()
    saved = handle()("report", **report)
    assert saved["state"] == "completed" and handle()("report", **report) == saved
    with pytest.raises(RequestError, match="work_order_scope_changed"):
        handle(qty=3)("report", **report)
    recipient = handle(task="other", qty=3)
    recipient("open", **opening)
    assert recipient("query")["borrow_id"]
    recipient("close")


def test_plain_task_cannot_become_trusted_by_using_identical_text(profile):
    create, _, _ = profile
    net = create()
    scope = dict(namespace="team", session="s", task="plain")
    values = [dict(location="col", qty=2)]
    text = work_order.WorkOrder.from_fields(fields()).bind(values)
    deadline = time.time() + 300
    net.dispatch("client", dict(scope, action="open", text=text, deadline=deadline, class_hint="warehouse"))
    adapter = net.work_order("client", session="s", task="plain", fields=fields(), values=values)
    with pytest.raises(RequestError, match="work_order_scope_changed"):
        adapter("query")
    with pytest.raises(RequestError, match="work_order_scope_changed"):
        adapter("open", deadline=deadline, class_hint="warehouse")
    assert net.dispatch("client", dict(scope, action="close"))["state"] == "closed"
