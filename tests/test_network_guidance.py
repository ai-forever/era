"""Only opted-in, authorized clients can continue a current owner-guided reading."""

import json
import time

import pytest

from era.core.decision_policy import decision_mode
from era.experience import borrows, memory
from era.hosts.host_signing import sign_host_event
from era.hosts.network_owner import RequestError
from . import test_network_receipt_recovery as infra
from .test_beta_choice_facts import CAPACITY, _readers

profile = infra.profile
pytestmark = infra.pytestmark


def _open(profile, monkeypatch, value=None):
    create, acl, transport = profile
    grant = json.loads(acl.read_text())
    grant["clients"]["client"]["permissions"].append("guidance")
    acl.write_text(json.dumps(grant))
    net = create()
    owner = net.owner
    deadline = time.time() + 540
    transport.seed = ("audit", "enrol", [dict(fact=CAPACITY, op="gte", value=35)], ["CSV"], "")
    owner.open_task("seed", "Prepare a CSV audit of the tank.", deadline=deadline, class_hint="dispatch")
    assert not owner.query("seed")["artifacts"]
    ack = owner.submit_report(
        "seed",
        outcome="success",
        journal="Checked the tank and prepared the report.",
        result="CSV report",
        experience_candidates=["Record the tank in the audit and verify the exported CSV row."],
    )
    (card,) = ack["publication_receipt"]["accepted_versions"]
    task = "Prepare the tank audit." if value is None else f"Prepare the audit for a tank of capacity {value}."
    reads = _readers(monkeypatch, transport, task, CAPACITY, value)
    scope = dict(namespace="team", session="r", task="x5")
    opened = net.dispatch("client", dict(scope, action="open", text=task, deadline=deadline, class_hint="dispatch"))
    query = dict(scope, action="query", guidance=True, budget=6000)
    old = net.dispatch("client", dict(scope, action="query"))
    assert not old["artifacts"] and "next" not in old and "revision" not in old and "state" not in old
    new = net.dispatch("client", query)
    assert new["state"] == "needs_address" and not new["artifacts"] and not reads
    assert old["borrow_id"] == new["borrow_id"]
    assert new["revision"] == 0 and not new["ready_to_execute"]
    assert new == net.dispatch("client", query)
    prompt = new["next"]
    (option,) = prompt["choices"]
    assert set(option) == {"label", "id"} and option["label"].lower() == "csv"
    assert card["id"] not in json.dumps(prompt) and CAPACITY not in json.dumps(prompt)
    choice = dict(
        scope,
        action=prompt["action"],
        revision=new["revision"],
        borrow_id=new["borrow_id"],
        clarification_id=prompt["clarification_id"],
        choice_id=option["id"],
    )
    return net, opened["observation_scope"], query, choice, prompt["decline_choice_id"], card


@pytest.mark.parametrize("mode", ["soft", "bastion"], ids=["legacy-context-cannot-override-owner", "bastion"])
@pytest.mark.parametrize("value,decline,state", [(None, False, "needs_evidence"), (35, False, "ready"), (34, False, "empty"), (35, True, "declined")])
def test_wire_snapshot(profile, monkeypatch, mode, value, decline, state):
    create, _, transport = profile
    with decision_mode(mode):
        net, _, query, choice, no, card = _open(profile, monkeypatch, value)
        if decline:
            choice["choice_id"] = no
        result = net.dispatch("client", choice)
        assert result["state"] == state, result
        assert result["ready_to_execute"] is (state == "ready")
        assert result["borrow_id"] == choice["borrow_id"] and result["revision"] >= 1
        assert [(a["id"], a["version"]) for a in result["artifacts"]] == ([(card["id"], card["version"])] if state == "ready" else [])
        assert net.owner.memory_mode == "bastion"
        assert result["delivery_decision"] == ("yes" if state == "ready" else "no")
        if state == "needs_evidence":
            assert result["next"] == {"action": "await_host", "required_checks": [{"fact": CAPACITY, "source": "host"}]}
            assert "execution_plan" not in result and "application_templates" not in result
            assert card["id"] not in json.dumps(result) and "scope" not in result
        calls = transport.counts
        assert net.dispatch("client", query) == result
        assert net.dispatch("client", choice) == result
        restarted = create()
        assert restarted.dispatch("client", choice) == result
        assert transport.counts == calls
        history = borrows.delivery_history(result["borrow_id"])
        assert len(history) == result["revision"] and all(not row["learning_applied"] for row in history)


def test_wrong_context_grant_or_competing_choice(profile, monkeypatch):
    net, _, query, choice, no, _ = _open(profile, monkeypatch, 35)
    _, acl, _ = profile
    for changes in (dict(revision=1), dict(borrow_id="other"), dict(task="other"), dict(choice_id="9" * 64), dict(clarification_id="8" * 64)):
        with pytest.raises(RequestError, match="address_context_changed"):
            net.dispatch("client", dict(choice, **changes))
    for changes in (dict(facts={CAPACITY: 35}), dict(query="different"), dict(revision=True)):
        with pytest.raises(RequestError):
            net.dispatch("client", dict(choice, **changes))
    old = json.loads(acl.read_text())
    for missing in ("read", "guidance"):
        grant = json.loads(json.dumps(old))
        grant["clients"]["client"]["permissions"].remove(missing)
        acl.write_text(json.dumps(grant))
        for request in (choice, query):
            with pytest.raises(RequestError, match="access_denied"):
                net.dispatch("client", request)
    old["clients"]["other"] = old["clients"]["client"]
    acl.write_text(json.dumps(old))
    with pytest.raises(RequestError, match="address_context_changed"):
        net.dispatch("other", choice)
    assert net.dispatch("client", choice)["state"] == "ready"
    with pytest.raises(RequestError, match="address_context_changed"):
        net.dispatch("client", dict(choice, choice_id=no))
    assert net.dispatch("client", query)["state"] == "ready"


def test_revoke_before_answer(profile, monkeypatch):
    net, _, query, choice, _, card = _open(profile, monkeypatch, 35)
    memory.revoke(card["id"], "retired")
    for request in (choice, query):
        with pytest.raises(RequestError, match="address_context_changed"):
            net.dispatch("client", request)


def test_trusted_host_refresh(profile, monkeypatch):
    net, scope, query, choice, _, card = _open(profile, monkeypatch)
    assert net.dispatch("client", choice)["state"] == "needs_evidence"
    owner = net.owner
    source = dict(kind="resource_json", path="report.json")
    binding = dict(fact=CAPACITY, source=source, selector=["capacity"], predicate="scalar", ttl_seconds=60)
    (owner.service.root / "observation-bindings.json").write_text(json.dumps({"approved": dict(tool_name="check", binding=binding)}), "utf8")

    def signed(event, value):
        observation = dict(
            event="observation_source", binding_id="approved", tool_name="check", source=source, source_value={"capacity": value}, observed_at=time.time()
        )
        return sign_host_event(owner.host_key_path, dict(scope, event_id=event, observation=observation))

    positive = signed("capacity-good", 35)
    with pytest.raises(RequestError, match="invalid_signed_observation"):
        net.dispatch("client", dict(namespace="team", session="r", task="x5", action="observation", signed=positive))
    assert not owner.accept_host_event(positive)["replayed"]
    answer = net.dispatch("client", query)
    assert answer["state"] == "ready" and answer["ready_to_execute"]
    assert answer["artifacts"][0]["id"] == card["id"]
    assert answer["revision"] == 2 and choice["borrow_id"] == answer["borrow_id"]
    assert owner.accept_host_event(positive)["replayed"]
    assert net.dispatch("client", query) == answer
    with pytest.raises(RequestError, match="address_context_changed"):
        net.dispatch("client", choice)
    owner.accept_host_event(signed("capacity-low", 34))
    blocked = net.dispatch("client", query)
    assert not blocked["artifacts"] and not blocked["ready_to_execute"] and blocked["revision"] == 3
    assert owner.accept_host_event(positive)["replayed"]
    assert net.dispatch("client", query) == blocked


def test_mtls_two_options_and_decline_are_isolated(profile, tmp_path):
    """Actual loopback HTTPS. Three tasks in one session, one actor and a second certificate."""
    from . import test_beta_owner_deadlines as choices

    create, acl, transport = profile
    certs = infra._certificates(tmp_path)
    grants = {certs[user]: dict(namespace="team", client="reader", agent="worker", permissions=["read", "guidance"]) for user in ("reader", "other")}
    acl.write_text(json.dumps({"clients": grants}))
    net = create()
    deadline = time.time() + 540.375
    choices._seed(net.owner, transport, deadline, ["method-a", "method-b"])
    selected = []
    with infra._https(net, tmp_path) as (send, _):
        for index in range(3):
            scope = dict(namespace="team", session="r", task="mtls" + str(index))
            opened = send("reader", dict(scope, action="open", text="Prepare an audit", deadline=deadline, class_hint="dispatch"))
            query = dict(scope, action="query", guidance=True)
            result = send("reader", query)
            assert result["state"] == "needs_address" and not result["artifacts"] and not result.get("execution_plan")
            prompt = result["next"]
            assert {item["label"] for item in prompt["choices"]} == {"method-a", "method-b"}
            assert set(prompt) == {"action", "prompt", "choices", "decline_choice_id", "clarification_id"}
            assert opened["observation_scope"]["task_key"] not in json.dumps(prompt)
            choice = prompt["decline_choice_id"] if index == 2 else prompt["choices"][index]["id"]
            answer = dict(
                scope,
                action="clarify_address",
                clarification_id=prompt["clarification_id"],
                choice_id=choice,
                revision=result["revision"],
                borrow_id=result["borrow_id"],
            )
            with pytest.raises(RequestError) as err:
                send("other", answer)
            assert err.value.status == 409
            out = send("reader", answer)
            assert out == send("reader", answer)
            if index < 2:
                assert out["state"] == "ready" and len(out["artifacts"]) == 1
                selected.append(out["artifacts"][0]["id"])
            else:
                assert out["state"] == "declined" and not out["artifacts"]
        grants[certs["reader"]]["permissions"].remove("guidance")
        acl.write_text(json.dumps({"clients": grants}))
        with pytest.raises(RequestError) as err:
            send("reader", query)
        assert err.value.status == 403
    assert len(set(selected)) == 2


def test_stale_after_delivery(profile, monkeypatch):
    net, _, query, choice, _, card = _open(profile, monkeypatch, 35)
    assert net.dispatch("client", choice)["state"] == "ready"
    memory.revoke(card["id"], "retired")
    for request in (choice, query):
        denied = net.dispatch("client", request)
        assert not denied["artifacts"] and "next" not in denied and not denied["ready_to_execute"]
        assert denied["state"] == "unavailable"


def test_offer_expiry(profile, monkeypatch):
    from types import SimpleNamespace
    from era.hosts import network_owner

    net, _, query, choice, _, _ = _open(profile, monkeypatch)
    current = time.time()
    monkeypatch.setattr(network_owner, "time", SimpleNamespace(time=lambda: current + 541))
    for request in (choice, query):
        with pytest.raises(RequestError, match="task_expired") as err:
            net.dispatch("client", request)
        assert err.value.status == 410
