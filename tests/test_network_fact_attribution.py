"""Network read, attribution and safe interactive intent under an isolated PostgreSQL owner."""

import json
import pytest

from era.core.read_policy import read_policy
from era.experience import memory
from era.hosts.network_owner import RequestError
from tests import test_signed_step_recovery as lab

profile = lab.profile
pytestmark = lab.pytestmark
_TEXT = "Orion premiered in Lima"
_QUERY = "Where did Orion premiere?"


def _seed(profile, monkeypatch, period="", pre=None, invalid=False, *, correction=False):
    create, acl, model = profile
    network = lab._owner(create)
    statement = _TEXT + (" during " + period if period else "")
    if correction:
        statement = "Orion premiere location is Lima."
    evidence = "Correction: " + statement if correction else statement
    journal = ("Orion premiere location is Dublin.\r\n   " if correction else "") + evidence + "\nPrivate detail."
    history = []
    original = model.complete

    def provide(request, **kw):
        schema = (request.get("response_format") or {}).get("json_schema", {}).get("name")
        history.append(schema)
        if schema in {"era_fact_question_v1", "era_fact_check_v1"}:
            choices = request["response_format"]["json_schema"]["schema"]["properties"]["decision"]["enum"]
            binary = choices == ["yes", "no"]
            if schema == "era_fact_question_v1":
                assert "Lima" not in request["messages"][1]["content"]
                data = dict(decision="yes" if binary else "clarify", anchor="premiere")
            else:
                data = dict(decision="yes" if binary else "supported", issue="none", quote="Lima")
            request = dict(request, messages=[{"content": "[СБОРКА]"}, {"content": ""}])
            output = original(request, **kw)
        else:
            output = original(request, **kw)
            data = json.loads(output["choices"][0]["message"]["content"])
        if schema == "era_experience_intake_v1" and "fact_checks" in request["response_format"]["json_schema"]["schema"]["properties"]:
            data["fact_checks"] = [dict(item=0, assessment="reported", relation="none", compared=[], support=evidence, question="")]
        if schema == "era_fact_typing_v1":
            data.update(kind="знание", claim=dict(subject="Orion", value="Lima", period=period, polarity="positive"))
            data["beacon"].update(address=dict(goal="identify premiere location", relation="show to premiere location", constraints=[]), pre=pre or [])
        if schema == "beacon_situation_encoding_v4":
            data.update(goal="determine premiere location", relation="show to premiere location")
        output["choices"][0]["message"]["content"] = json.dumps(data, ensure_ascii=False)
        return output

    monkeypatch.setattr(model, "complete", provide)
    scope, opened, _, _ = lab._open(network, "source", "Record the announcement.")
    item = dict(
        type="fact",
        status="observed_success",
        goal="Record the event location",
        when="During the premiere",
        action="Read the venue announcement",
        result=statement,
        check="The venue is in the event announcement.",
        limits="Limited to the announced premiere",
        evidence=evidence,
    )
    report = dict(
        scope,
        action="report",
        operation="announcement",
        outcome="success",
        journal=journal,
        result="Recorded",
        positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[item]),
    )
    receipt = network.dispatch("client", report)
    assert receipt["state"] == "completed" and receipt["report_accepted"], receipt
    if invalid:
        assert receipt["admitted"] == [] and receipt["candidates"][0]["reason"] == "unbound_fact"
        assert network.dispatch("client", report) == receipt
        return
    aid = receipt["admitted"][0]["id"]
    card = memory.artifact_view(aid)
    assert "claim" in json.loads(card["beacon_json"]), card
    return network, aid, history, acl


def test_indented_correction_survives_publication_and_source_recheck(profile, monkeypatch):
    net, aid, _, _ = _seed(profile, monkeypatch, correction=True)
    _, _, query, reply = lab._open(net, "reader", _QUERY)
    (advisory,) = reply["advisories"]
    assert advisory["id"] == aid and "Lima" in advisory["body"]
    assert "Dublin" not in str(reply) and "Private detail" not in str(reply)
    assert net.dispatch("client", query) == reply


def test_all_modes_one_snapshot_no_executable_or_cross_subject_delivery(profile, monkeypatch):
    net, aid, history, _ = _seed(profile, monkeypatch)
    for mode in ("dual", "single", "selective"):
        history.clear()
        with read_policy(mode):
            _, _, query, d = lab._open(net, "reader-" + mode, _QUERY)
            assert not d["artifacts"] and not d.get("execution_plan")
            assert d.get("fact_status") == "attributed", d
            (item,) = d["advisories"]
            assert item["id"] == aid and item["body"].endswith(_TEXT) and "unverified" in item["body"]
            assert "Private" not in str(d) and not item["executable"] and d["ready_to_execute"] is False
            assert history.count("beacon_situation_encoding_v4") == (2 if mode == "dual" else 1)
            assert net.dispatch("client", query) == d
    for i, question in enumerate(("Where did Lyra premiere?", "Where did Orion premiere in 2019?", "Where did Orion not premiere?")):
        d = lab._open(net, "different" + str(i), question)[3]
        assert not d["advisories"] and not d["artifacts"] and aid not in str(d) and "Lima" not in str(d)
    memory.revoke(aid, "Withdrawn by owner")
    replay = net.dispatch("client", query)
    assert not replay["advisories"] and not replay["artifacts"]


def test_clarify_once_and_bind_to_task(profile, monkeypatch):
    net, aid, history, acl = _seed(profile, monkeypatch, "2021")
    scope, _, query, d = lab._open(net, "reader", _QUERY)
    assert not d["advisories"] and "Lima" not in str(d) and aid not in str(d) and "2021" not in str(d)
    prompt = d["clarification"]
    assert prompt["field"] == "period" and prompt["may_decline"]
    assert net.dispatch("client", query) == d
    net = lab._owner(profile[0])
    assert net.dispatch("client", query) == d
    answer = dict(scope, action="answer_clarification", clarification_id=prompt["clarification_id"], answer="2021")
    grants = json.loads(acl.read_text())
    grants["clients"]["peer"] = dict(namespace="team", client="other", agent="peer", permissions=["read"])
    acl.write_text(json.dumps(grants))
    with pytest.raises(RequestError):
        net.dispatch("peer", answer)
    with pytest.raises(RequestError):
        net.dispatch("client", dict(answer, task="elsewhere"))
    accepted = net.dispatch("client", answer)
    assert accepted["advisories"][0]["id"] == aid
    assert net.dispatch("client", answer) == net.dispatch("client", query) == accepted
    assert history.count("era_fact_question_v1") == history.count("era_fact_check_v1") == 1
    with pytest.raises(RequestError):
        net.dispatch("client", dict(answer, answer="2020"))
    net.dispatch("client", dict(scope, action="close"))
    with pytest.raises(RequestError):
        net.dispatch("client", answer)


def test_refusal_and_withdrawal(profile, monkeypatch):
    net, aid, history, _ = _seed(profile, monkeypatch, "2021")
    from era.hosts import fact_review

    original = fact_review._call
    arbitrations = []

    def final(n, k, t, oid, system, role, payload, props):
        if system.startswith("ERA_FACT_ARBITRATION_V1"):
            assert role == "fa" and payload["clarification_complete"] and payload["intent"] == {}
            arbitrations.append(oid)
            return dict(decision="no", comparison="unsupported", quote="", reason="The reader did not supply a year.")
        return original(n, k, t, oid, system, role, payload, props)

    monkeypatch.setattr(fact_review, "_call", final)
    for name in ("decline", "no-input", "revoked"):
        scope, _, query, d = lab._open(net, name, _QUERY)
        answer = dict(scope, action="answer_clarification", clarification_id=d["clarification"]["clarification_id"])
        if name == "decline":
            resp = net.dispatch("client", dict(answer, answer="отказ"))
            assert resp.get("fact_status") == "declined" and not resp.get("clarification") and not resp["advisories"]
            assert net.dispatch("client", query) == resp
            assert "era_fact_check_v1" not in history
        elif name == "no-input":
            resp = net.dispatch("client", dict(answer, answer="не знаю"))
            assert resp.get("fact_status") == "needs_evidence" and not resp.get("clarification") and not resp["advisories"]
            assert net.dispatch("client", query) == resp
        else:
            memory.revoke(aid, "Withdrawn")
            with pytest.raises(RequestError):
                net.dispatch("client", dict(answer, answer="2021"))
    assert history.count("era_fact_check_v1") == len(arbitrations) == 1


def test_do_not_silently_admit_unaddressable_claim(profile, monkeypatch):
    _seed(profile, monkeypatch, pre=[dict(fact="event venue", op="eq", value="Lima")], invalid=True)


def test_no_question_about_missing_authorization(profile, monkeypatch):
    net, aid, _, _ = _seed(profile, monkeypatch, pre=[dict(fact="permission", op="eq", value=True)])
    d = lab._open(net, "reader", _QUERY)[3]
    assert not d["advisories"] and not d.get("clarification") and not d["artifacts"]
    assert "Lima" not in str(d) and aid not in str(d)
