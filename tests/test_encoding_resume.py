"""Loss of an acknowledgement must not cause another attempt or a stale delivery."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time
from unittest.mock import patch

import pytest

from era.experience import memory
from era.foundation import config
from era.models.model_transport import ModelTransportError
from . import test_network_receipt_recovery as lab
from .test_memory_publication_postgres import _card, _contract

profile = lab.profile
pytestmark = lab.pytestmark


@pytest.mark.parametrize("available", ["XML", "TSV"])
def test_format_conflict_survives_reopen_until_explicit_retry(profile, available):
    create, _, model = profile
    owner = create().owner
    owner.open_task("shipping", "Ship this report. Use TSV output.", class_hint="dispatch", deadline=time.time() + 180)
    contract = _contract("ship")
    contract["address"]["constraints"] = [available]
    _card("ship", contract=contract, status=config.ST_VERIFIED)
    original = model.complete
    calls = []

    def respond(request, **kwargs):
        if "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" in request["messages"][0]["content"]:
            model.plan = {"goal": "ship", "labels": ["TSV"] if calls else []}
            calls.append(1)
        return original(request, **kwargs)

    with patch.object(model, "complete", side_effect=respond):
        initial = _query(owner)
        status = initial["availability"]
        assert status["error_code"] == "independent_readings_disagree" and status["disagreement_fields"] == ["constraints"]
        assert status["automatic_retry"] is False and not initial["artifacts"] and len(calls) == 2
        owner = create().owner
        assert _query(owner)["availability"] == status and len(calls) == 2
        recovered = _recover(owner)
        assert recovered["encoding_recovery"]["status"] == "recovered"
        assert len(recovered["artifacts"]) == int(available == "TSV")
        assert _recover(create().owner)["borrow_id"] == recovered["borrow_id"] and len(calls) == 4


class LostResponse(Exception):
    pass


def _failed_query(profile, pre=None):
    create, _, model = profile
    owner = create().owner
    owner.open_task("shipping", "Ship this report.", class_hint="dispatch", deadline=time.time() + 180)
    _card("ship", contract=_contract("ship", pre), status=config.ST_VERIFIED)
    error = ModelTransportError("model_http_status", dispatch_started=True, evidence={"http_status": 429})
    with patch.object(model, "complete", side_effect=error):
        initial = owner.query("shipping", budget=2200, query="report")
    assert initial["availability"]["reason"] == "protocol_failure"
    return owner, initial["borrow_id"]


def _recover(owner):
    return owner.retry_encoding("shipping", recovery_id="attempt")


def _query(owner):
    return owner.query("shipping", budget=2200, query="report")


def _cut(owner, cut):
    service = owner.service
    method = {"before_attach": "_attach_encoding", "attached": "_finish_encoding", "current": "_current_slice", "event": "_event", "sent": "_deliver"}[cut]
    original = getattr(owner if cut == "sent" else service, method)

    def stop(*args, **kwargs):
        if cut in ("before_attach", "attached", "sent"):
            raise LostResponse
        result = original(*args, **kwargs)
        if cut == "current" or args[3] == "encoding_recovery_result":
            raise LostResponse
        return result

    with (
        patch.object(owner if cut == "sent" else service, method, stop),
        patch.object(memory, "resolve_situation", return_value=dict(goal="ship", relation="dispatch", constraints=[])) as encode,
    ):
        with pytest.raises(LostResponse):
            _recover(owner)
        encode.assert_called_once()


@pytest.mark.parametrize("cut", ["before_attach", "attached", "current", "event", "sent"])
@pytest.mark.parametrize("query_first", [False, True])
def test_one_claim_survives_lost_result(profile, cut, query_first):
    create, _, model = profile
    owner, old = _failed_query(profile)
    _cut(owner, cut)
    calls = model.counts
    owner = create().owner
    pending = owner.status()["unresolved_operations"]
    if cut != "sent":
        assert len(pending) == 1 and pending[0]["state"] == ("pending" if cut == "before_attach" else "finalizing")
        with pytest.raises(RuntimeError, match="reconcile_original"):
            owner.retry_encoding("shipping", recovery_id="different")
    with pytest.raises(ValueError, match="initial_slice_identity_changed"):
        owner.query("shipping")
    first = _query(owner) if query_first else _recover(owner)
    new = first["borrow_id"]
    assert new != old and first["artifacts"] and not owner.status()["unresolved_operations"]
    for index in range(2):
        current = owner if index == 0 else create().owner
        restored = _recover(current)
        assert restored["encoding_recovery"] == dict(recovery_id="attempt", original_borrow_id=old, attempt=1, status="recovered")
        assert restored["borrow_id"] == _query(current)["borrow_id"] == new
        task = current.service.session_task(current._sid(), "shipping")
        assert task["encoding_recovery_attempts"] == 1 and "encoding_recovery_finishing" not in task
        for kind in ("encoding_recovery_requested", "encoding_recovery_result"):
            assert current.service.db.execute("SELECT COUNT(*) FROM events WHERE kind=? AND task_key='shipping'", (kind,)).fetchone()[0] == 1
    assert model.counts == calls


def test_cancel_before_attach_closes_only_the_saved_replacement(profile):
    create, _, model = profile
    owner, _ = _failed_query(profile)
    _cut(owner, "before_attach")
    calls = model.counts
    owner = create().owner
    owner.interrupt_task("shipping")
    owner = create().owner
    owner.interrupt_task("shipping")
    assert not owner.status()["unresolved_operations"]
    for method in (_recover, _query):
        with pytest.raises((ValueError, RuntimeError)):
            method(owner)
    assert model.counts == calls


def test_recovery_does_not_replay_a_revoked_preview(profile):
    from era.experience.memory_mutations import revoke

    owner, _ = _failed_query(profile, [dict(fact="declared.number.tank.capacity", op="gte", value=35)])
    _cut(owner, "attached")
    task = owner.service.session_task(owner._sid(), "shipping")
    (preview,) = task["slice"]["conditional_previews"]
    revoke(preview["artifact_id"], "withdrawn")
    for method in (_recover, _query, _recover):
        reply = method(owner)
        assert not reply["artifacts"] and not reply.get("conditional_previews")


def test_identical_replays_after_commit_share_one_receipt(profile):
    owner, _ = _failed_query(profile)
    _cut(owner, "attached")
    gate = Barrier(2)

    def worker():
        gate.wait(timeout=10)
        return _recover(owner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = [pool.submit(worker) for _ in range(2)]
        assert a.result() == b.result()
    assert owner.service.db.execute("SELECT COUNT(*) FROM events WHERE kind='encoding_recovery_result'").fetchone()[0] == 1


def test_no_automatic_dispatch_after_lost_encoding(profile):
    owner, _ = _failed_query(profile)
    with patch.object(owner.service.backend, "retrieve", side_effect=TimeoutError) as send:
        with pytest.raises(TimeoutError):
            _recover(owner)
        for method in (_query, _recover):
            with pytest.raises(RuntimeError, match="operation_unresolved"):
                method(owner)
        send.assert_called_once()
    assert owner.status()["unresolved_operations"][0]["state"] == "unknown"
    owner.interrupt_task("shipping")
    assert not owner.status()["unresolved_operations"]


@pytest.mark.parametrize("mode", ["legacy", "foreign", "cancel", "ambiguous"])
def test_finish_requires_active_and_matching_receipts(profile, mode):
    owner, _ = _failed_query(profile)
    _cut(owner, "attached")
    svc, sid = owner.service, owner._sid()
    task = svc.session_task(sid, "shipping")
    binding = task.pop("encoding_recovery_finishing")
    if mode == "cancel":
        owner.interrupt_task("shipping")
        assert not owner.status()["unresolved_operations"]
        for method in (_recover, _query):
            with pytest.raises((ValueError, RuntimeError)):
                method(owner)
        return
    if mode == "foreign":
        task["borrow_id"] = "different"
    if mode == "ambiguous":
        svc._event("another:claim", sid, "shipping", "encoding_recovery_requested", binding["lineage"])
    svc._save_task(sid, "shipping", task, task["state"])
    if mode == "legacy":
        assert _recover(owner)["borrow_id"] == binding["borrow_id"]
    else:
        with pytest.raises(ValueError, match="encoding_recovery_"):
            _recover(owner)
        with pytest.raises(ValueError, match="borrow_task_binding_mismatch" if mode == "foreign" else "encoding_recovery_"):
            _query(owner)
        assert svc.db.execute("SELECT COUNT(*) FROM events WHERE kind='encoding_recovery_result'").fetchone()[0] == 0
