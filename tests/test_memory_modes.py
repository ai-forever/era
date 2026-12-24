"""Policy, FA-only owner, and work-order integration regression checks."""

import json
import os
import time
from types import SimpleNamespace
import pytest

from era.cli.arguments import build_parser
from era.core.decision_policy import decision_mode, memory_mode, is_strict
from era.experience import work_order
from era.experience.work_order import WorkOrderConflict
from era.hosts.network_owner import NetworkOwner, RequestError
from era.hosts.standalone_session import StandaloneSession
import sys
import subprocess
from pathlib import Path
from era.models.model_registry import ModelProvider, use_model_provider
from era.models.model_role_transport import active_role
from era.hosts.standalone_session import initialize


def setup_args(*options):
    return build_parser().parse_args(["setup", "--namespace", "team", "--data-root", "demo", *options])


def test_modes():
    assert setup_args().memory_mode == "bastion"
    for m in ("Bastion", "Solo", "Anarchy"):
        assert setup_args("--memory-mode", m).memory_mode == m.lower()
        with decision_mode(m.lower()):
            assert memory_mode() == m.lower()
            assert is_strict() == (m == "Bastion")
            with decision_mode("anarchy"):
                assert not is_strict()
            assert memory_mode() == m.lower()
    for old in ("soft", "strict", "", "off"):
        with pytest.raises(SystemExit):
            setup_args("--memory-mode", old)
        with pytest.raises(ValueError):
            memory_mode(old)


@pytest.mark.parametrize("reason", ["operator", "action", "task", "domain", "scope", "evidence", "ambiguity"])
def test_clear_negative_is_settled(reason, monkeypatch):
    reply = dict(decision="incompatible", basis="Conflicting procedure.", conflict=reason)
    monkeypatch.setattr(work_order.llm, "ask_role_json", lambda *a, **k: reply)
    with pytest.raises(WorkOrderConflict) as exc:
        work_order._review("fa", "Review", {}, "era_order_typing_v5")
    assert exc.value.conflict == reason
    for patch in (dict(basis=""), dict(conflict="other"), dict(conflict="none"), dict(decision="faithful")):
        broken = {**reply, **patch}
        monkeypatch.setattr(work_order.llm, "ask_role_json", lambda *a, **k: broken)
        with pytest.raises(ValueError) as error:
            work_order._review("fa", "Review", {}, "era_order_typing_v5")
        assert not isinstance(error.value, WorkOrderConflict)


def test_order_api():
    fields = dict(
        schema="work-order-v2",
        goal="Sort labels",
        relation="labels to list",
        standard="labels",
        revision=2,
        operator="manual",
        input_schema={"type": "string"},
        output_schema={"type": "string"},
        constraints=[],
        criterion="Ascending order",
    )

    def dispatch(who, request):
        order, text = work_order._ORDER.get()
        assert order.invocation(text)["input"] == "cba" and order.standard == "labels"
        assert request.pop("text", text) == text
        assert request["task"] == "one" and request["namespace"] == "test" and who == "fp"
        return request["action"]

    net = SimpleNamespace(namespace="test", dispatch=dispatch)
    send = NetworkOwner.work_order(net, "fp", session="s", task="one", fields=fields, values="cba")
    fields["standard"] = "modified"
    for action in ("open", "query", "report", "close"):
        assert send(action) == action
        assert work_order._ORDER.get() is None
    for override in (dict(text="changed"), dict(session="t"), dict(task="two"), dict(namespace="other")):
        with pytest.raises(RequestError):
            send("open", **override)


@pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="Disposable PostgreSQL required")
@pytest.mark.parametrize("mode", ["solo", "anarchy"])
@pytest.mark.parametrize("scenario", ["network", "contract", "report", "revisions", "ranking"])
def test_owner_controls(mode, tmp_path, scenario):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, sys.path)))
    proc = subprocess.run(
        [sys.executable, "-B", __file__, mode, str(tmp_path), scenario],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.returncode == 0, proc.stderr[-2500:]


def _exercise(tmp_path, mode, monkeypatch, scenario):
    from era.hosts import direct_memory

    calls = []

    class Local:
        def complete(self, request, *, deadline, is_active):
            assert memory_mode() == mode and active_role.get() == "fa" and is_active()
            schema = request["response_format"]["json_schema"]
            packet = json.loads(request["messages"][1]["content"])
            calls.append(schema["name"])
            if schema["name"] == "era_fa_write_v1":
                assert ("reject" in schema["schema"]["properties"]["decision"]["enum"]) == (mode == "solo")
                cards = packet["cards"]
                if scenario == "revisions" and cards:
                    # Prefer the first textual match. A different contract must not even be offered.
                    assert len(cards) == 1
                    reply = dict(decision="copy", target=cards[0]["id"])
                else:
                    reply = dict(decision="new", target="")
            else:
                if scenario == "ranking":
                    assert packet["done_criteria"] == "Match the destination"
                    assert len(packet["cards"]) <= 24
                    priority = {"local": 0, "broad": 1}
                    labels = [(json.loads(card["body"])["body"], card["id"]) for card in packet["cards"]]
                    ids = [aid for _, aid in sorted((priority[k], aid) for k, aid in labels if k in priority)]
                else:
                    ids = [card["id"] for card in packet["cards"]]
                reply = dict(ids=[] if packet["query"] == "Withhold" and mode == "solo" else ids)
            return dict(
                model=request["model"],
                _era_transport=dict(status="completed", backend="offline", model=request["model"], model_identity_verified=True),
                choices=[dict(message=dict(role="assistant", content=json.dumps(reply)), finish_reason="stop")],
            )

    settings = dict(
        model_backend="offline", role_models={k: {"model": "offline-" + k} for k in ("worker", "fa")}, context_tokens=262144, max_output_tokens=4096
    )
    acl = tmp_path / "grants.json"
    grants = {"clients": {"fp": dict(client="user", agent="worker", namespace="team", permissions=["read", "publish", "revoke"])}}
    acl.write_text(json.dumps(grants))
    deadline = time.time() + 600
    with use_model_provider(ModelProvider("offline", lambda cfg: Local())):
        cfg = initialize(tmp_path / "owner", "team", settings, memory_mode=mode)["config"]
        if scenario == "contract":
            from tests.test_work_contract import fields

            with StandaloneSession(cfg) as first:
                author = NetworkOwner(first, acl).work_order("fp", session="s", task="author", fields=fields(), values=[dict(location="col", qty=2)])
                author("open", deadline=deadline, class_hint="warehouse.author")
                assert author("query")["state"] == "empty"
        with StandaloneSession(cfg) as owner:
            if scenario == "contract":
                _contract_binding(NetworkOwner(owner, acl), deadline, calls)
            elif scenario == "revisions":
                _revision_family(NetworkOwner(owner, acl), deadline)
            elif scenario == "ranking":
                _ranked_budget(NetworkOwner(owner, acl), deadline)
            elif scenario == "report":
                _report_validation(NetworkOwner(owner, acl), deadline, calls)
            else:
                _network(owner, acl, deadline, mode, calls, monkeypatch, direct_memory, grants)


def _revision_family(net, deadline):
    from tests.test_work_contract import fields

    def open_order(key, revision):
        send = net.work_order("fp", session="s", task=key, fields=fields(revision=revision), values=[dict(location="col", qty=2)])
        send("open", deadline=deadline, class_hint="warehouse.count")
        return send

    saved = []
    for key, revision in (("first", 7), ("other", 8), ("again", 7)):
        send = open_order(key, revision)
        receipt = send("report", operation=key, outcome="success", journal="Counted units", result="2", experience_candidates=["Sum matching rows"])
        saved.append(receipt["fa_decisions"][0])
    first, other, again = saved
    assert [row["reason"] for row in saved] == ["new", "new", "copy"]
    assert again["family"] == first["family"] != other["family"]
    assert again["version"] == 2 and again["parent"] == first["id"]
    for revision, expected in ((7, again), (8, other)):
        reader = open_order("check" + str(revision), revision)
        (card,) = reader("query")["advisories"]
        assert card["id"] == expected["id"]
        reader("close")


def _ranked_budget(net, deadline):
    def send(task, action, **data):
        return net.dispatch("fp", dict(namespace="team", session="s", task=task, action=action, **data))

    def open_task(task):
        send(task, "open", deadline=deadline, text="Sort parcels", class_hint="shipping", done_criteria="Match the destination")

    # Newest first. The exact match is the sole card beyond the first page.
    for index, label in enumerate(["local", "broad", *(str(n) for n in range(23))]):
        task = f"author{index}"
        open_task(task)
        send(task, "report", operation=task, outcome="success", journal="Sorted", result="OK", experience_candidates=[label])
    cost = (len(json.dumps({"type": "experience", "body": "local"}, separators=(",", ":")).encode()) + 2) // 3
    for task, budget, expected in (("one", cost, ["local"]), ("both", 6000, ["local", "broad"])):
        open_task(task)
        result = send(task, "query", budget=budget)
        assert [json.loads(c["body"])["body"] for c in result["advisories"]] == expected
        assert not result["ready_to_execute"]
        send(task, "close")


def _contract_binding(net, deadline, calls):
    from tests.test_work_contract import fields

    def handle(task="author", revision=7, qty=2):
        return net.work_order("fp", session="s", task=task, fields=fields(revision=revision), values=[dict(location="col", qty=qty)])

    author = handle()
    report = dict(operation="write", outcome="success", journal="Counted boxes", result="2", experience_candidates=["Sum matching rows"])
    receipt = dict(action="receipt", namespace="team", operation="write")

    def unbound(action, **payload):
        return net.dispatch("fp", dict(action=action, namespace="team", session="s", task="author", **payload))

    for wrong in (handle(revision=8), handle(qty=3), unbound):
        for action, payload in (("report", report), ("query", {}), ("close", {})):
            with pytest.raises(RequestError, match="work_order_scope_changed") as error:
                wrong(action, **payload)
            assert error.value.status == 409
        assert net.cached_receipt("fp", receipt) is None
    assert calls == []
    saved = handle()("report", **report)
    assert len(saved["admitted"]) == 1 and net.cached_receipt("fp", receipt) == saved
    assert author("report", **report) == saved
    with pytest.raises(RequestError, match="work_order_scope_changed"):
        handle(revision=8)("report", **report)
    reader = handle("reader", qty=3)
    reader("open", deadline=deadline, class_hint="warehouse.reader")
    assert [v["id"] for v in reader("query")["advisories"]] == [saved["admitted"][0]["id"]]
    reader("close")


def _report_validation(net, deadline, calls):
    scope = dict(namespace="team", session="s", task="job")
    net.dispatch("fp", dict(scope, action="open", text="Count boxes", deadline=deadline))
    net.dispatch("fp", dict(scope, action="query"))
    base = dict(scope, action="report", operation="save")
    valid = dict(base, outcome="success", journal="Counted boxes", result="2", experience_candidates=["Count each box"])
    invalid = [base, dict(valid, outcome="typo")]
    for field, limit in (("outcome", 16), ("journal", 131072), ("result", 131072)):
        invalid.append({k: v for k, v in valid.items() if k != field})
        invalid.extend(dict(valid, **{field: value}) for value in (None, 1, "  ", "x" * (limit + 1)))
    receipt = dict(namespace="team", action="receipt", operation="save")
    for request in invalid:
        with pytest.raises(RequestError, match="invalid_(outcome|journal|result)") as error:
            net.dispatch("fp", request)
        assert error.value.status == 400
        assert net.cached_receipt("fp", receipt) is None
    assert calls == []
    saved = net.dispatch("fp", valid)
    assert saved["report_accepted"] and len(saved["admitted"]) == 1
    assert net.dispatch("fp", valid) == net.dispatch("fp", receipt) == saved
    assert calls == ["era_fa_write_v1"]


def _network(owner, acl, deadline, mode, calls, monkeypatch, direct_memory, grants):
    net = NetworkOwner(owner, acl)

    def send(key, action, **opts):
        return net.dispatch("fp", dict(action=action, namespace="team", session="s", task=key, **opts))

    with pytest.raises(RequestError, match="unexpected_field"):
        send("one", "open", text="Task", deadline=deadline, memory_mode="bastion")
    opened = send("one", "open", text="Task", deadline=deadline)
    assert send("one", "open", text="Task", deadline=deadline) == opened
    report = dict(operation="put", outcome="success", result="Recorded", journal="Observed", experience_candidates=["A correct procedure", "Extra information"])
    with monkeypatch.context() as m:
        # A malformed response halfway through a batch leaves no partial version.
        original = direct_memory._ask

        def fail(stage, instruction, packet, props):
            if packet.get("cards"):
                raise ValueError("invalid_fa_selection")
            return original(stage, instruction, packet, props)

        m.setattr(direct_memory, "_ask", fail)
        with pytest.raises(ValueError, match="invalid_fa_selection"):
            send("one", "report", **report)
        assert not list(owner.direct._pages(""))[0]
    receipt = send("one", "report", **report)
    assert len(receipt["admitted"]) == 2 and not receipt["application_verification"]["credited"]
    op = dict(action="receipt", namespace="team", operation="put")
    assert net.cached_receipt("fp", op) == receipt == send("one", "report", **report)
    with pytest.raises(RequestError, match="operation_payload_changed"):
        send("one", "report", **dict(report, result="changed"))
    with pytest.raises(RequestError, match="task_closed"):
        send("one", "open", text="Task", deadline=deadline)
    acl.write_text('{"clients":{}}')
    with pytest.raises(RequestError, match="access_denied"):
        net.cached_receipt("fp", op)
    acl.write_text(json.dumps(grants))
    send("two", "open", text="Help", deadline=deadline)
    assert len(send("two", "query")["advisories"]) == 2
    assert len(send("two", "query", query="Withhold")["advisories"]) == (0 if mode == "solo" else 2)
    assert send("two", "query", budget=1)["state"] == "empty"
    with pytest.raises(RequestError, match="invalid_budget"):
        send("two", "query", budget=True)
    # Exercise the same owner over real loopback TLS, including certificate
    # identity, a retried publication and a grant change on a live server.
    from tests.test_network_receipt_recovery import _certificates, _https

    ids = _certificates(acl.parent)
    grants["clients"][ids["writer"]] = grants["clients"]["fp"]
    acl.write_text(json.dumps(grants))
    with _https(net, acl.parent) as (wire, _):
        with pytest.raises(RequestError, match="invalid_outcome") as error:
            wire("writer", dict(action="report", namespace="team", session="s", task="two", operation="empty"))
        assert error.value.status == 400
        assert wire("writer", op) == receipt
        assert wire("writer", dict(action="report", namespace="team", session="s", task="one", **report)) == receipt
        query = dict(action="query", namespace="team", session="s", task="two", query="Проверка 🔎")
        result = wire("writer", query)
        assert result["memory_mode"] == mode and not result["ready_to_execute"]
        assert len(result["advisories"]) == 2
        with pytest.raises(RequestError, match="unexpected_field"):
            wire("writer", dict(query, memory_mode="bastion"))
        with pytest.raises(RequestError, match="access_denied"):
            wire("other", op)
        del grants["clients"][ids["writer"]]
        acl.write_text(json.dumps(grants))
        with pytest.raises(RequestError, match="access_denied"):
            wire("writer", op)

    for admitted in receipt["admitted"]:
        net.dispatch("fp", dict(action="revoke", namespace="team", artifact=admitted["id"], reason="test"))
    assert not send("two", "query")["advisories"]
    with net.db:
        net.db.execute("UPDATE standalone_task_limits SET deadline=0 WHERE session_id=?", (net.sid,))
    assert len(net.release_expired_reads()) == 1
    assert not net.release_expired_reads()
    with pytest.raises(RequestError):
        send("two", "query")
    assert set(calls) == {"era_fa_write_v1", "era_fa_search_v1"}


if __name__ == "__main__":
    with pytest.MonkeyPatch.context() as monkeypatch:
        _exercise(Path(sys.argv[2]), sys.argv[1], monkeypatch, sys.argv[3])
