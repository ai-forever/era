"""Owner boundary, replay and simultaneous completion on temporary storage."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from types import SimpleNamespace

import pytest

from era.hosts import standalone_session
from . import test_network_receipt_recovery as lab

profile = lab.profile
pytestmark = lab.pytestmark


def _open(s, key, deadline, text="Prepare an audit"):
    return s.open_task(key, text, deadline=deadline, class_hint="dispatch")


def _payload(tag="check"):
    return dict(
        outcome="success",
        journal="checked",
        result="ready",
        experience_candidates=[f"Record parcel {tag} by identifier and verify its current address before dispatch."],
    )


def _count(s, kind):
    return s.service.db.execute("SELECT COUNT(*) FROM events WHERE kind=?", (kind,)).required_row()[0]


def _seed(s, transport, deadline, labels):
    for i, label in enumerate(labels):
        key = "seed" + str(i)
        transport.seed = (key, "enrol", [], [label] if label else [], "")
        _open(s, key, deadline)
        s.query(key)
        response = s.submit_report(key, **_payload(key))
        assert response["publication_receipt"]["accepted_versions"], response["publication_receipt"]


@pytest.mark.parametrize("stage", ["begin_task", "get_slice", "clarify_address", "finish_task"])
@pytest.mark.parametrize("offset", [-0.001, 0, 0.001])
def test_deadline_at_return(profile, monkeypatch, stage, offset):
    create, _, transport = profile
    s = create().owner
    deadline = time.time() + 540.375
    if stage == "clarify_address":
        _seed(s, transport, deadline, ["method-a", "method-b"])
    if stage != "begin_task":
        _open(s, "k", deadline)
    if stage in ("clarify_address", "finish_task"):
        initial = s.query("k")
    if stage == "finish_task" and offset < 0:
        # Publication still needs a real call budget after staging.
        offset = -30.0
    before = _count(s, "FA_publication")
    current = [time.time()]
    original = getattr(s.service, stage)

    def delayed(*a, **kw):
        result = original(*a, **kw)
        current[0] = deadline + offset
        return result

    monkeypatch.setattr(standalone_session, "time", SimpleNamespace(time=lambda: current[0]))
    monkeypatch.setattr(s.service, stage, delayed)

    def invoke():
        if stage == "begin_task":
            return _open(s, "k", deadline)
        if stage == "get_slice":
            return s.query("k")
        if stage == "clarify_address":
            prompt = initial["clarification"]
            return s.clarify_address("k", clarification_id=prompt["clarification_id"], choice_id=prompt["choices"][0]["choice_id"])
        return s.submit_report("k", **_payload())

    if offset < 0:
        result = invoke()
        assert result
        if stage == "finish_task":
            assert _count(s, "FA_publication") == before + 1
        elif stage == "clarify_address":
            assert result["artifacts"]
    else:
        if stage == "finish_task":
            assert invoke()["reason"] == "inactive_before_publication"
        else:
            with pytest.raises(RuntimeError, match="standalone_task_cancelled_or_expired"):
                invoke()
        assert _count(s, "FA_publication") == before
        with pytest.raises(RuntimeError, match="standalone_task_cancelled_or_expired"):
            s.query("k")
    assert current[0] == deadline + offset


def test_withdrawal_between_first_selection_and_delivery(profile, monkeypatch):
    from era.experience import memory

    create, _, transport = profile
    deadline = time.time() + 540.375
    s = create().owner
    _seed(s, transport, deadline, [""])
    _open(s, "read", deadline)
    original = s.service.get_slice

    def selected(*a, **kw):
        answer = original(*a, **kw)
        memory.revoke(answer["artifacts"][0]["id"], "retired")
        return answer

    with monkeypatch.context() as test:
        test.setattr(s.service, "get_slice", selected)
        receipt = s.query("read")
    assert receipt["historical"] and not receipt["artifacts"]
    assert s.query("read") == receipt


@pytest.mark.parametrize("change", ["revoke", "expire"])
def test_stale_delivery_not_reissued_on_reopen(profile, change):
    from era.experience import memory
    from era.storage import database

    create, _, transport = profile
    deadline = time.time() + 540.375
    s = create().owner
    _seed(s, transport, deadline, [""])
    _open(s, "k", deadline)
    initial = s.query("k")
    aid = initial["artifacts"][0]["id"]
    bid = initial["borrow_id"]
    if change == "revoke":
        memory.revoke(aid, "retired")
    else:
        with database.atomic() as db:
            db.execute("UPDATE borrows SET expires_at=? WHERE id=?", (time.time() - 1, bid))
    for restart in (False, True):
        if restart:
            s = create().owner
        replay = _open(s, "k", deadline)
        assert replay["slice"]["historical"] and replay["slice"]["borrow_id"] == bid
        assert not replay["slice"]["artifacts"]
        if change == "revoke":
            receipt = s.query("k")
        else:
            with pytest.raises(standalone_session.ExpiredDelivery) as error:
                s.query("k")
            receipt = error.value.receipt
        assert receipt["historical"] and receipt["borrow_id"] == bid and not receipt["artifacts"]
        assert s.service.session_task(s._sid(), "k")["slice"]["artifacts"][0]["id"] == aid


def test_restart_after_each_lost_reply(profile, monkeypatch):
    create, _, transport = profile
    deadline = time.time() + 540.375
    s = create().owner
    _seed(s, transport, deadline, ["method-a", "method-b"])

    def recover(method, invoke, field):
        nonlocal s
        saved = {}
        original = getattr(s.service, method)

        def disconnected(*args, **kw):
            saved.update(original(*args, **kw))
            raise RuntimeError("reply lost")

        with monkeypatch.context() as test:
            test.setattr(s.service, method, disconnected)
            with pytest.raises(RuntimeError, match="reply lost"):
                invoke()
        calls = transport.counts
        s = create().owner
        replay = invoke()
        expected = saved[field]
        if field == "task_result":
            assert expected["replayed"] is False
            expected = {**expected, "replayed": True}
        assert replay[field] == expected and transport.counts == calls
        return replay

    recover("begin_task", lambda: _open(s, "k", deadline), "task_id")
    prompt = recover("get_slice", lambda: s.query("k"), "clarification")["clarification"]
    answer = dict(clarification_id=prompt["clarification_id"], choice_id=prompt["choices"][0]["choice_id"])
    recover("clarify_address", lambda: s.clarify_address("k", **answer), "artifacts")
    with pytest.raises(ValueError, match="clarification_not_current"):
        s.clarify_address("k", clarification_id=prompt["clarification_id"], choice_id=prompt["decline_choice_id"])
    recover("finish_task", lambda: s.submit_report("k", **_payload(), publish=False), "task_result")
    with pytest.raises(ValueError, match="task_result_already_recorded"):
        s.submit_report("k", **_payload("different"))
    assert _count(s, "task_result") == 3 and _count(s, "FA_publication") == 2


def test_reopen_and_delayed_publication(profile, monkeypatch):
    create, _, transport = profile
    s = create().owner
    deadline = time.time() + 540.375
    first = _open(s, "k", deadline)
    assert _open(s, "k", deadline)["task_id"] == first["task_id"]
    for end, txt in ((deadline + 0.125, "Prepare an audit"), (deadline, "New task")):
        with pytest.raises(ValueError, match="standalone_task_identity_or_deadline_changed"):
            _open(s, "k", end, txt)
    assert s.query("k")["borrow_id"] == s.query("k")["borrow_id"]
    with pytest.raises(ValueError, match="standalone_initial_slice_identity_changed"):
        s.query("k", budget=3000)
    payload = _payload()
    receipt = s.submit_report("k", **payload, publish=False)
    assert receipt["publication"] == "not_requested"
    s = create().owner
    assert s.submit_report("k", **payload)["publication"] == "not_requested"
    assert _count(s, "FA_publication") == 0

    def before_publication(*a, **kw):
        raise RuntimeError("before dispatch")

    with monkeypatch.context() as test:
        test.setattr(s.service, "publish_experience", before_publication)
        with pytest.raises(RuntimeError, match="before dispatch"):
            s.submit_report("k", **payload, publish=True)
    s = create().owner
    original = s.service.journal.commit_publication

    def delayed(*a, **kw):
        original(*a, **kw)
        raise RuntimeError("lost confirmation")

    with monkeypatch.context() as test:
        test.setattr(s.service.journal, "commit_publication", delayed)
        with pytest.raises(RuntimeError, match="lost confirmation"):
            s.submit_report("k", **payload)
    calls = transport.counts
    with pytest.raises(ValueError, match="publication_already_started"):
        s.interrupt_task("k")
    s = create().owner
    accepted = s.submit_report("k", **payload)["publication_receipt"]
    assert accepted["accepted_versions"]
    assert s.submit_report("k", **payload, publish=True)["publication_receipt"] == accepted
    assert transport.counts == calls
    assert _count(s, "FA_publication") == _count(s, "task_result") == 1
    assert _open(s, "next", deadline)["task_id"] != first["task_id"]


def test_two_clients_same_report(profile, tmp_path):
    create, acl, transport = profile
    ids = lab._certificates(tmp_path)
    principal = dict(namespace="team", client="worker", agent="writer", permissions=["read", "publish"])
    acl.write_text(json.dumps({"clients": {ids[k]: principal for k in ("writer", "reader")}}))
    owner = create()
    with lab._https(owner, tmp_path) as (send, _):
        scope = dict(namespace="team", session="s", task="test")
        send("writer", dict(scope, action="open", text="Prepare an audit", deadline=time.time() + 540.375, class_hint="dispatch"))
        send("writer", dict(scope, action="query"))
        req = lab._report(scope, n=1)
        barrier = threading.Barrier(2)

        def submit(name):
            barrier.wait(timeout=10)
            return send(name, req)

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(submit, ("writer", "reader"))
        assert a == b and a["state"] == "completed" and len(a["candidates"]) == 1
    calls = transport.counts
    owner = create()
    assert owner.dispatch(ids["reader"], req) == a
    assert transport.counts == calls
    assert _count(owner.owner, "task_result") == _count(owner.owner, "FA_publication") == 1
