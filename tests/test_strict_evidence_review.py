"""Owner policy, verifier objections, evidence-bound final FA and one neutral clarification."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from era.core.decision_policy import decision_mode, is_strict
from era.core.evidence_policy import minimum_evidence
from era.experience import memory
from era.hosts import fact_review
from era.hosts.network_owner import RequestError
from tests import test_network_fact_attribution as prior

profile = prior.profile


def test_decision_is_owner_local():
    assert is_strict()
    with pytest.raises(ValueError), decision_mode("other"):
        pass
    with decision_mode("soft"):
        assert not is_strict()
        with decision_mode("bastion"):
            assert is_strict()
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(is_strict).result()
        assert not is_strict()
    assert is_strict()


def _vote(decision, comparison, quote=""):
    return dict(decision=decision, comparison=comparison, quote=quote, reason="Checked the literal record and the direction.")


@pytest.mark.parametrize(
    "vote,expected",
    [
        (_vote("supported", "equivalent", "Lima"), "supported"),
        (_vote("supported", "equivalent", "Oslo"), "invalid"),
        (_vote("supported", "equivalent", "Orion"), "invalid"),
        (_vote("supported", "conflict", "Lima"), "invalid"),
        (_vote("clarify", "ambiguous"), "clarify"),
        (_vote("insufficient", "unsupported"), "insufficient"),
        (_vote("different", "conflict"), "different"),
        (_vote("different", "conflict", "Lima"), "invalid"),
        ({}, "invalid"),
        (None, "invalid"),
    ],
)
def test_final_fa_cannot_fabricate_or_skip_proof(monkeypatch, vote, expected):
    task = dict(envelope=dict(text=prior._QUERY), situation=dict(goal="identify premiere location", relation="show to premiere location"))
    cards = [
        dict(id="x", semantic_review=True, requires_alignment=True, quote=prior._TEXT, claim=dict(statement=prior._TEXT, value="Lima", **task["situation"]))
    ]
    calls = []

    def call(n, k, t, o, system, role, payload, props):
        calls.append(role)
        if role == "verifier":
            return dict(decision="missing", issue="relation", quote="Orion")
        if not is_strict():
            assert "kernel" not in payload
            return dict(decision="supported", issue="none", quote="Lima")
        assert payload["kernel"] == ["relation_not_matched_by_kernel", "verifier_objection"]
        assert payload["verifier"]["issue"] == "relation" and payload["claims"][0]["citation"] == prior._TEXT
        return vote

    monkeypatch.setattr(fact_review, "_call", call)
    with decision_mode("soft"):
        assert fact_review.check(None, "k", task, "id", cards, "", "")["decision"] == "missing"
    assert calls == ["verifier", "fa"]
    calls.clear()
    with decision_mode("bastion"):
        assert fact_review.check(None, "k", task, "id", cards, "", "")["decision"] == expected
    assert calls == ["verifier", "fa"]


@pytest.mark.parametrize("denial", [dict(decision="restriction", issue="source", quote="Orion"), {}, dict(decision="supported", issue="none", quote="Oslo")])
def test_hard_restrictions_never_go_to_final_fa(monkeypatch, denial):
    calls = []
    monkeypatch.setattr(fact_review, "_call", lambda *a: calls.append(a[5]) or denial)
    with decision_mode("strict"):
        d = fact_review.check(
            None, "k", dict(envelope={"text": prior._QUERY}), "op", [dict(quote=prior._TEXT, claim=dict(statement=prior._TEXT, value="Lima"))], "", ""
        )
    assert calls == ["verifier"] and d["decision"] in {"invalid", "restriction"}


@prior.pytestmark
def test_scoped_real_network_semantic_denial_clarification_and_replay(profile, monkeypatch):
    net, aid, history, _ = prior._seed(profile, monkeypatch)
    model = profile[2]
    base = model.complete
    calls = []

    def change(req, **kw):
        output = base(req, **kw)
        schema = (req.get("response_format") or {}).get("json_schema", {}).get("name")
        if schema == "beacon_situation_encoding_v4":
            obj = output["choices"][0]["message"]
            obj["content"] = json.dumps(dict(json.loads(obj["content"]), goal="identify debut venue", relation="production to debut venue"))
        return output

    monkeypatch.setattr(model, "complete", change)

    def judge(n, k, t, oid, system, role, data, props):
        calls.append((role, system.splitlines()[0]))
        if role == "verifier":
            return dict(decision="missing", issue="relation", quote="Orion")
        if "ERA_FACT_INTENT_V1" in system:
            assert data == dict(question=prior._QUERY)
            return dict(question="Which aspect of the premiere do you mean?")
        assert data["verifier"]["issue"] == "relation"
        if not data["intent"]:
            return _vote("clarify", "ambiguous")
        return _vote("supported", "equivalent", "Lima")

    monkeypatch.setattr(fact_review, "_call", judge)
    with decision_mode("soft"):
        locked = prior.lab._open(net, "legacy", prior._QUERY)[3]
        assert not locked.get("advisories") and "Lima" not in str(locked)
        assert locked["clarification"]["field"] == "intent"
        assert [role for role, _ in calls] == ["verifier", "fa", "fa"]
    calls.clear()
    with decision_mode("bastion"):
        with minimum_evidence("confirmed"):
            assert not prior.lab._open(net, "evidence", prior._QUERY)[3].get("advisories") and not calls
        scope, _, query, d = prior.lab._open(net, "strict", prior._QUERY)
        assert not d["advisories"] and "Lima" not in str(d)
        assert d["clarification"]["field"] == "intent"
        req = dict(scope, action="answer_clarification", clarification_id=d["clarification"]["clarification_id"], answer="The premiere location.")
        reply = net.dispatch("client", req)
        assert reply["advisories"][0]["id"] == aid and not reply["artifacts"] and not reply["ready_to_execute"]
        assert net.dispatch("client", query) == reply and len(calls) == 5
        with pytest.raises(RequestError):
            net.dispatch("client", dict(req, answer="Other answer"))
    with decision_mode("soft"):
        assert net.dispatch("client", query) == net.dispatch("client", req) == reply and len(calls) == 5
    memory.revoke(aid, "Recalled by the original owner")
    assert not net.dispatch("client", query).get("advisories")
    with pytest.raises(RequestError):
        net.dispatch("client", req)
