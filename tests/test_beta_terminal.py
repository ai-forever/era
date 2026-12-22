"""Recover signed observations and handle confirmed encoding refusals."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path
import time
from unittest.mock import patch
from uuid import uuid4

import pytest

from era.experience import memory
from era.foundation import config as settings
from era.foundation.llm_errors import LLMError
from era.foundation.runtime_io import digest
from era.hosts.desktop_session import DesktopBusy, dispatch
from era.hosts.host_signing import sign_host_event
from era.hosts.standalone_session import StandaloneSession
from era.models.model_transport import ModelTransportError
from . import test_network_receipt_recovery
from .test_memory_publication_postgres import _card, _contract

profile = test_network_receipt_recovery.profile
pytestmark = test_network_receipt_recovery.pytestmark


def test_pending_observation_matches_in_sdk_and_desktop(profile, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    _, _, model = profile
    config = tmp_path / "owner" / "owner-session.json"
    owner = StandaloneSession(config)
    request.addfinalizer(owner.dispose)
    sid = str(uuid4())
    ask = Namespace(action="ask", task_key="check", text="Check a local report.", budget=2048)
    status = Namespace(action="status")
    project = str(tmp_path.resolve())
    owner.start(sid, "project-" + digest(project)[:24], project, client="codex-desktop-skill", build="desktop-skill-v1")
    owner.open_task(ask.task_key, ask.text, class_hint="dispatch", deadline=time.time() + 180)
    owner.query(ask.task_key, budget=ask.budget)
    source = dict(kind="resource_json", path="report.json")
    binding = dict(fact="permit.granted", source=source, selector=["ok"], predicate="scalar", ttl_seconds=60)
    (owner.service.root / "observation-bindings.json").write_text(json.dumps({"approved": dict(tool_name="check", binding=binding)}), "utf8")
    observation = dict(event="observation_source", binding_id="approved", tool_name="check", source=source, source_value={"ok": True}, observed_at=time.time())
    event = dict(event_id="signed-check", namespace="team", session_id=sid, task_key=ask.task_key, observation=observation)
    signed = sign_host_event(owner.host_key_path, event)
    with patch.object(owner.service, "refresh", side_effect=RuntimeError("cut")), pytest.raises(RuntimeError, match="cut"):
        owner.follow_up(ask.task_key, observation_event_id=event["event_id"], query="Check again", signed=signed)
    owner.dispose()
    owner = StandaloneSession(config)
    request.addfinalizer(owner.dispose)
    snapshot = owner.status()
    assert snapshot["reason"] == "observation_refresh_incomplete" and snapshot["automatic_retry"] is False
    assert "repeat_signed_follow_up" in snapshot["next_action"] and snapshot["task_key"] == ask.task_key
    calls = model.counts
    with pytest.raises(ValueError, match="observation_refresh_incomplete"):
        owner.query(ask.task_key)
    with pytest.raises(DesktopBusy) as exc:
        dispatch(owner, ask, sid, tmp_path)
    assert dispatch(owner, status, sid, tmp_path)["reason"] == exc.value.detail["reason"] == snapshot["reason"]
    peer = dispatch(owner, status, str(uuid4()), tmp_path)
    assert peer["tasks"] == [] and peer["reason"] != snapshot["reason"] and "reuse_arguments" not in peer
    assert model.counts == calls
    delivery = owner.follow_up(ask.task_key, observation_event_id=event["event_id"], query="Check again", signed=signed)
    assert "reason" not in owner.status() and delivery["borrow_id"]
    assert owner.service.db.execute("SELECT COUNT(*) FROM events WHERE event_id=?", (event["event_id"],)).required_row()[0] == 1
    owner.interrupt_task(ask.task_key)
    assert owner.close()["status"] == "OFF"


@pytest.mark.parametrize("failure", ["confirmed", "ambiguous", "unconfirmed"])
def test_encoding_rate_limit_is_distinct_from_an_ambiguous_dispatch(profile, failure: str) -> None:
    create, _, transport = profile
    owner = create().owner
    owner.open_task("shipping", "Ship this report.", class_hint="dispatch", deadline=time.time() + 180)
    _card("ship", contract=_contract("ship"), status=settings.ST_VERIFIED)
    error = {
        "confirmed": ModelTransportError("model_http_status", dispatch_started=True, evidence={"http_status": 429}),
        "ambiguous": ModelTransportError("model_http_failed", dispatch_started=True),
        "unconfirmed": LLMError(error_type="rate_limit"),
    }[failure]
    with patch.object(transport, "complete", side_effect=error) as encode:
        if failure != "confirmed":
            with pytest.raises(LLMError):
                owner.query("shipping")
            assert owner.status()["unresolved_operations"]
            return
        initial = owner.query("shipping")
        assert not initial["artifacts"] and initial["availability"]["error_code"] == "rate_limit"
        assert initial["availability"]["automatic_retry"] is False
        assert initial["availability"]["response_sha256"] is None
        assert owner.query("shipping")["borrow_id"] == initial["borrow_id"]
        encode.assert_called_once()
    assert not owner.status()["unresolved_operations"]
    with patch.object(memory, "resolve_situation", return_value=dict(goal="ship", relation="dispatch", constraints=[])) as encode:
        recovered = owner.retry_encoding("shipping", recovery_id="retry")
        same = owner.retry_encoding("shipping", recovery_id="retry")
        assert recovered["encoding_recovery"]["status"] == "recovered"
        assert recovered["borrow_id"] == same["borrow_id"] != initial["borrow_id"]
        encode.assert_called_once()
    owner.interrupt_task("shipping")
    assert owner.close()["status"] == "OFF"
