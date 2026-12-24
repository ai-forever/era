"""A real Solo owner with an offline FA trying to ask indefinitely."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from era.core.decision_policy import memory_mode
from era.hosts import shared_graph
from era.hosts.network_owner import NetworkOwner, RequestError
from era.hosts.standalone_session import StandaloneSession, initialize
from era.hosts.solo_interview import Interview
from era.models.model_registry import ModelProvider, use_model_provider
from era.models.model_role_transport import active_role

CRITERION = "Exclude damaged frames."


def _interview():
    return Interview(SimpleNamespace(lane="solo", owner=SimpleNamespace(_sid=lambda: "s"), db=None), "key", "write")


def test_supplements_preserve_worker_contract():
    from era.core.worker_report import field_issues

    proposal = dict(
        type="procedure",
        status="observed_success",
        goal="Pack frames",
        action="Add padding",
        result="Glass protected",
        check="Inspect corners",
        limits="Wood frames",
        evidence="Pack OK",
    )
    interview = _interview()
    interview.history = [
        dict(item=1, field="input", answer="Glass frames", answer_kind="content"),
        dict(item=1, field="check", answer="Check seal", answer_kind="content"),
    ]
    supplemented = interview.enrich(proposal, 1)
    assert interview.enrich(proposal, 0) == proposal and "when" not in proposal
    assert not field_issues(supplemented, "Pack OK")
    assert supplemented["when"] == "Glass frames" and supplemented["check"] == "Inspect corners Check seal"


def test_repeated_information_forces_the_final_fa_decision():
    interview = _interview()
    interview.history = [dict(item=0, field="input", answer="Pack the frames.", answer_kind="content")]
    props = dict(decision={"type": "string", "enum": ["new", "reject"]}, target={"type": "string", "enum": [""]})

    def ask(stage, instruction, packet, choices):
        assert stage == "write" and choices == props and packet["clarification_history"] == interview.history
        return dict(decision="reject", target="")

    reply = interview.decide(ask, "write", "", {"task": "Pack the frames"}, props)
    assert reply["decision"] == "reject"


def test_anarchy_preserves_original_fa_choices():
    from era.hosts.direct_memory import DirectMemory

    direct = object.__new__(DirectMemory)
    direct.mode = "anarchy"
    with pytest.MonkeyPatch.context() as monkeypatch:

        def ask(stage, instruction, packet, props):
            assert stage == "write" and props == {"decision": {"type": "string", "enum": ["new"]}, "target": {"type": "string", "enum": [""]}}
            assert "clarif" not in instruction and "clarification_history" not in packet
            return dict(decision="new", target="")

        monkeypatch.setattr("era.hosts.direct_memory._ask", ask)
        assert direct._classify("Task", {"body": "Pack"}, [[]], {}) == ("new", None)


@pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="Disposable PostgreSQL required")
def test_solo_interview(tmp_path):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, sys.path)))
    proc = subprocess.run(
        [sys.executable, "-B", __file__, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.returncode == 0, proc.stderr[-3500:]


class Local:
    def __init__(self):
        self.calls = []

    def complete(self, request, *, deadline, is_active):
        assert memory_mode() == "solo" and active_role.get() == "fa" and is_active()
        schema = request["response_format"]["json_schema"]
        props = schema["schema"]["properties"]
        stage = schema["name"]
        data = json.loads(request["messages"][1]["content"])
        assert data["done_criteria"] == CRITERION
        self.calls.append((stage, data))
        history = data.get("clarification_history", [])
        if stage == "era_fa_question_v1":
            assert "cards" not in data
            if data["phase"] == "read":
                assert "CARD_SECRET" not in str(data)
            reply = {"question": "Which " + data["field"] + " is relevant?"}
        elif stage == "era_fa_write_v1":
            first = "CARD_SECRET" in data["incoming"]["body"]
            if first:
                reply = dict(decision="new", target="")  # v1 legacy response
            elif "clarify:input" in props["decision"]["enum"]:
                assert len(history) < 2 and not any(t["answer_kind"] == "unknown" for t in history)
                reply = dict(decision="clarify:when" if history else "clarify:input", target="")
            else:
                reply = dict(decision="reject" if history[-1]["answer_kind"] == "unknown" else "new", target="")
        else:
            assert stage == "era_fa_search_v1"
            if "clarify:input" in props["ids"]["items"]["enum"]:
                assert len(history) < 2 and not any(t["answer_kind"] == "unknown" for t in history)
                reply = {"ids": ["clarify:when" if history and data["query"] != "repeat field" else "clarify:input"]}
            else:
                assert history
                reply = {"ids": [v["id"] for v in data["cards"] if "CARD_SECRET" in v["body"]]}
        return dict(
            model=request["model"],
            _era_transport=dict(status="completed", backend="offline", model=request["model"], model_identity_verified=True),
            choices=[dict(message=dict(role="assistant", content=json.dumps(reply)), finish_reason="stop")],
        )


def _send(net, key, action, **opts):
    return net.dispatch("fp", dict(action=action, namespace="team", session="s", task=key, **opts))


def _open(net, key):
    return _send(net, key, "open", text="Pack the frames", class_hint="exhibits.packing", deadline=time.time() + 180, done_criteria=CRITERION)


def _report(op, *items):
    return dict(operation=op, outcome="success", result="packed", journal="Packing log", experience_candidates=list(items))


def _reply(question, answer):
    return dict(clarification_id=question["clarification_id"], clarification_answer=answer)


def _answer(net, key, question, answer):
    return _send(net, key, "answer_clarification", clarification_id=question["clarification_id"], answer=answer)


def _exercise(tmp_path):
    settings = dict(
        model_backend="offline", role_models={k: {"model": "offline-" + k} for k in ("worker", "fa")}, context_tokens=262144, max_output_tokens=4096
    )
    acl = tmp_path / "grants.json"
    acl.write_text(json.dumps({"clients": {"fp": dict(client="user", agent="worker", namespace="team", permissions=["read", "publish", "revoke"])}}))
    provider = Local()
    with use_model_provider(ModelProvider("offline", lambda cfg: provider)):
        cfg = initialize(tmp_path / "owner", "team", settings, memory_mode="solo")["config"]
        report = _report("batch", "CARD_SECRET", "Pad frames")
        with StandaloneSession(cfg) as owner:
            net = NetworkOwner(owner, acl)
            _open(net, "w")
            assert _send(net, "w", "query")["state"] == "empty" and not provider.calls
            q1 = _send(net, "w", "report", **report)
            assert q1["questions"][0]["item"] == 1 and q1["round"] == 1 and q1["phase"] == "write"
            assert not q1["admitted"] and not list(shared_graph.rows(owner, include_history=True))
            assert not net.cached_receipt("fp", dict(namespace="team", action="receipt", operation="batch"))
            count = len(provider.calls)

        with StandaloneSession(cfg) as owner:
            net = NetworkOwner(owner, acl)
            assert _send(net, "w", "report", **report) == q1 and count == len(provider.calls)
            with pytest.raises(RequestError, match="operation_payload_changed"):
                _send(net, "w", "report", **dict(report, journal="swapped"), **_reply(q1, "abc"))
            q2 = _send(net, "w", "report", **report, **_reply(q1, "wood"))
            assert q2["round"] == 2 and q2["clarification_id"] != q1["clarification_id"]
            assert not list(shared_graph.rows(owner, include_history=True))
            count = len(provider.calls)
            assert _send(net, "w", "report", **report, **_reply(q1, "wood")) == q2
            assert _send(net, "w", "report", **report) == q2 and count == len(provider.calls)
            with pytest.raises(RequestError, match="clarification_answer_changed"):
                _send(net, "w", "report", **report, **_reply(q1, "swapped"))
            done = _send(net, "w", "report", **report, **_reply(q2, "before shipping"))
            assert len(done["admitted"]) == 2
            assert any("before shipping" in c["body"] for c in shared_graph.rows(owner))
            count = len(provider.calls)
            assert _send(net, "w", "report", **report, **_reply(q2, "before shipping")) == done
            assert _send(net, "w", "report", **report) == done and count == len(provider.calls)
            with pytest.raises(RequestError, match="clarification_answer_changed"):
                _send(net, "w", "report", **report, **_reply(q2, "swapped"))
            with net.db:
                net.db.execute("UPDATE standalone_task_limits SET deadline=0 WHERE session_id=?", (net.sid,))
            assert _send(net, "w", "report", **report, **_reply(q2, "before shipping")) == done
            with pytest.raises(RequestError, match="clarification_answer_changed"):
                _send(net, "w", "report", **report, **_reply(q2, "different"))
            assert count == len(provider.calls)
            for key, text, state in [("deny", "не могу ответить", "completed"), ("withdraw", "decline", "cancelled")]:
                _open(net, key)
                req = _report(key, "Check destination")
                q = _send(net, key, "report", **req)
                result = _send(net, key, "report", **req, **_reply(q, text))
                assert result["state"] == state and not result["admitted"]
                if key == "deny":
                    assert result["fa_decisions"][0]["reason"] == "fa_rejected"
            _open(net, "r")
            _open(net, "other")
            q = _send(net, "r", "query")
            assert q["phase"] == "read" and "CARD_SECRET" not in str(q)
            assert not q["ready_to_execute"] and not q["advisories"] and not q["artifacts"]
            with pytest.raises(RequestError):
                _answer(net, "other", q, "glass")
            count = len(provider.calls)

        with StandaloneSession(cfg) as owner:
            net = NetworkOwner(owner, acl)
            assert _send(net, "r", "query") == q and count == len(provider.calls)
            q2 = _answer(net, "r", q, "glass")
            assert q2["round"] == 2 and not q2["advisories"]
            assert _answer(net, "r", q, "glass") == q2
            final = _answer(net, "r", q2, "glass")
            assert len(final["advisories"]) == 1
            count = len(provider.calls)
            assert _answer(net, "r", q2, "glass") == _send(net, "r", "query") == final
            with pytest.raises(RequestError, match="clarification_answer_changed"):
                _answer(net, "r", q2, "wood")
            assert count == len(provider.calls)
            for query, answer, state in [("no info", "unknown", "advice_only"), ("repeat field", "glass", "advice_only"), ("abort", "decline", "cancelled")]:
                ask = _send(net, "r", "query", query=query)
                got = _answer(net, "r", ask, answer)
                assert got["state"] == state
                assert _send(net, "r", "query", query=query) == got
            net.dispatch("fp", dict(action="revoke", namespace="team", artifact=final["advisories"][0]["id"], reason="test"))
            assert _answer(net, "r", q2, "glass")["state"] == _send(net, "r", "query")["state"] == "empty"
            _send(net, "r", "close")
            with pytest.raises(RequestError):
                _answer(net, "r", q2, "glass")
            assert owner.service.verify_journal()["status"] == "verified"


if __name__ == "__main__":
    _exercise(Path(sys.argv[1]))
