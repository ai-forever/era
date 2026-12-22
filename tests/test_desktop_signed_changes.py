"""Signed changes withdraw the current delivery before local reselection."""

from __future__ import annotations

import json
import time
from unittest.mock import patch

import pytest

from era.hosts.autonomy import AutonomyService, CoreBackend
from era.hosts.host_signing import provision_host_key, sign_host_event
from . import test_postgres_storage

cluster = test_postgres_storage.cluster
FACT = "permit.granted"
KEY = ("active", "selection")
CARD = {"id": "permit", "version": 1, "body": "Use the procedure", "beacon": {"pre": [{"fact": FACT, "op": "eq", "value": True}]}}


class _Backend(CoreBackend):
    def bind_namespace(self, namespace):
        self.namespace = namespace

    def begin(self, session, envelope, operation_id):
        return {"task_id": "dispatch", "agent_id": "reader"}

    def retrieve(self, session, task, budget, query):
        return {"borrow_id": "borrow", "artifacts": []}

    def refresh(self, session, task, situation, operation_id, observation_receipt):
        cards = [CARD] if situation.get("facts", {}).get(FACT) is True else []
        return {"payload": {"borrow_id": "borrow", "artifacts": cards}}

    def check_delivery(self, task):
        pass

    def validate_replay(self, session, task):
        return True


@pytest.mark.parametrize("kind", ["deny", "write"])
@pytest.mark.parametrize("mode", ["normal", "crash", "legacy"])
def test_signed_reselection_replay(cluster, tmp_path, kind, mode):
    service = AutonomyService(tmp_path, "desk", _Backend())
    try:
        service.activate(KEY[0], "project", tmp_path, "client", "local", [], learning=False)
        service.begin_task(*KEY, "Check source")
        assert not service.get_slice(*KEY)["artifacts"]
        key = provision_host_key(service.root)
        source = dict(kind="resource_json", path="report.json")
        binding = dict(fact=FACT, source=source, selector=["ok"], predicate="scalar", ttl_seconds=60)
        (service.root / "observation-bindings.json").write_text(json.dumps({"approved": dict(tool_name="check", binding=binding)}), "utf8")

        def signed(event, value):
            if value is None:
                observation = dict(event="tool_result", effect="write", affected_facts=[FACT])
            else:
                observation = dict(
                    event="observation_source", binding_id="approved", tool_name="check", source=source, source_value={"ok": value}, observed_at=time.time()
                )
            return sign_host_event(key, dict(event_id=event, namespace="desk", session_id=KEY[0], task_key=KEY[1], observation=observation))

        def count(event):
            return service.db.execute("SELECT COUNT(*) FROM events WHERE event_id=?", (event,)).required_row()[0]

        service.accept_host_event(signed("initial", True))
        assert service.get_slice(*KEY)["artifacts"] == [CARD]
        value = False if kind == "deny" else None
        change = signed(kind, value)
        with patch.object(service.backend, "check_delivery", side_effect=RuntimeError("inactive")), pytest.raises(RuntimeError, match="inactive"):
            service.accept_host_event(change)
        assert count(kind) == 0 and service.get_slice(*KEY)["artifacts"] == [CARD]
        if mode != "normal":
            with patch.object(service, "refresh", side_effect=RuntimeError("cut")), pytest.raises(RuntimeError, match="cut"):
                service.accept_host_event(change)
            current = service.session_task(*KEY)
            assert current["pending_observation"]["event_id"] == kind and current["situation"]["facts"][FACT] is value
            assert not current["slice"]["artifacts"] and count(kind) == 1 and count(kind + ":refresh") == 0
            if mode == "legacy":
                # The incomplete record has neither the marker nor atomic withdrawal.
                current.pop("pending_observation")
                current["slice"]["artifacts"] = [CARD]
                service._save_task(*KEY, current, "running")
            service.close()
            service = AutonomyService(tmp_path, "desk", _Backend())
        if mode == "crash":
            with pytest.raises(ValueError, match="observation_refresh_incomplete"):
                service.get_slice(*KEY)
            with pytest.raises(ValueError, match="observation_refresh_incomplete"):
                service.accept_host_event(signed("unrelated", True))
            with pytest.raises(ValueError):
                service.accept_host_event(signed(kind, True))
            assert count("unrelated") == 0 and not service.session_task(*KEY)["slice"]["artifacts"]
        service.accept_host_event(change)
        assert not service.get_slice(*KEY)["artifacts"]
        assert service.accept_host_event(change)["replayed"]
        assert count(kind) == count(kind + ":refresh") == 1 and count(kind + ":projection") == int(kind == "deny")
        assert service.session_task(*KEY)["situation"]["facts"][FACT] is value
        assert not service.get_slice(*KEY)["artifacts"]
        assert count("initial:refresh") == 1
        # Emulate an older journal with a stale projection/selection pair.
        legacy = service.session_task(*KEY)
        legacy["slice"]["artifacts"] = [CARD]
        service._save_task(*KEY, legacy, "running")
        assert not service.begin_task(*KEY, "Check source")["slice"]["artifacts"]
        assert not service.get_slice(*KEY)["artifacts"]
        service.accept_host_event(signed("renew", True))
        assert service.get_slice(*KEY)["artifacts"] == [CARD]
        assert service.accept_host_event(change)["replayed"]
        assert service.get_slice(*KEY)["artifacts"] == [CARD]
    finally:
        service.close()
