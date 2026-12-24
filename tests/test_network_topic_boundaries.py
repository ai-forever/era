"""A fictional festival. The model transport is scripted here, the database and interview are real."""

from copy import deepcopy
import json
import time
import pytest

from era.core.decision_policy import decision_mode
from era.foundation.runtime_io import digest
from era.hosts import fact_origins, fact_pending
from era.hosts.network_owner import RequestError
from tests import test_network_fact_attribution as prior

profile = prior.profile
pytestmark = prior.pytestmark
CASES = {
    "a": ("Orion", "Dublin", "The Dublin ticket is for a rehearsal. I mistook the rehearsal for the world premiere."),
    "b": ("Orion", "Oslo", "I invented the Oslo venue. It was never listed in the premiere register."),
    "c": ("Orion", "Dublin", "unknown"),
    "d": ("Orion", "Oslo", "Oslo."),
    "e": ("Aurora", "Porto", "unknown"),
    "f": ("Aurora", "Porto", "Porto."),
    "g": ("Aurora", "Porto", "Ticket 81: Aurora, world premiere, Porto, May 4."),
    "h": ("Aurora", "Porto", "The printed festival ledger, entry 81, lists Aurora at the Porto Grand Theatre on May 4 as the world premiere."),
}
_QUERY = "Where did {name} premiere?"


def exercise(profile, monkeypatch, mode, key, transport=None):
    """Report each case in a fresh tenant and query both the prior knowledge and the new topic."""
    name, city, reply = CASES[key]
    statement = f"{name} premiered in {city}"
    net, seed, _, _ = prior._seed(profile, monkeypatch)
    now = time.time()
    for root, text in [
        ("ledger", "Orion premiered in Lima. The original signed festival ledger lists opening night."),
        ("admission", "Lima theatre entry scans for the first public performance. Orion premiered in Lima."),
    ]:
        fact_origins.register(net, prior._TEXT, prior._TEXT, root_sha256=digest(root), observed_at=now - 70, valid_until=now + 3600, observation=text)
    before = prior.lab._open(net, "before", prior._QUERY)[3]
    assert before["fact_status"] == "confirmed" and before["advisories"][0]["id"] == seed
    model = profile[2]
    base = model.complete
    calls = []
    memory = []
    first_question = "Which entry identifies the event as the world premiere rather than another screening?"

    def complete(request, **kw):
        schema = (request.get("response_format") or {}).get("json_schema", {}).get("name")
        calls.append(schema)
        if schema in ("era_fact_inquiry_v1", "era_fact_followup_v1", "era_experience_intake_v1", "era_strict_decision_v1"):
            payload = json.loads(request["messages"][1]["content"].split("\n\nERA_WORKER_CONTEXT_V1")[0])
            if schema in ("era_experience_intake_v1", "era_strict_decision_v1"):
                peers = payload["fact_context"][0]["memory"]
                memory.append([p["status"] for p in peers])
                assert memory[-1] == (["confirmed"] if name == "Orion" else [])
            shell = base(dict(request, messages=[{"content": "[СБОРКА]"}, {"content": ""}]), **kw)
            if transport:
                data = transport(request)
            elif schema == "era_strict_decision_v1":
                yes = key in ("g", "h")
                data = dict(
                    decisions=[
                        dict(
                            item=0,
                            decision="accept" if yes else "reject",
                            reason="attributed" if yes else "contradicted" if key in ("a", "b") else "unsupported",
                            quote=statement if yes else "",
                            relation="conflicts" if peers else "none",
                            compared=list(range(len(peers))),
                            basis="The cited entry identifies the venue." if yes else "Evidence does not support this venue.",
                        )
                    ]
                )
            elif schema == "era_fact_inquiry_v1":
                data = {"issues": []}
            elif schema == "era_fact_followup_v1":
                data = {"check": first_question}
            else:
                data = json.loads(base(request, **kw)["choices"][0]["message"]["content"])
                answered = payload["round"] > 1 and "final_review" not in payload
                peer = bool(peers)
                corrected = answered and key in ("a", "b")
                observed = answered and key in ("g", "h")
                data["fact_checks"] = [
                    dict(
                        item=0,
                        assessment="contradicted" if corrected else "reported" if observed else "insufficient",
                        relation="conflicts" if peer else "none",
                        compared=list(range(len(peers))),
                        support=statement if observed else "",
                        question="",
                        findings=dict(
                            h1="direct" if observed else "missing",
                            h2="contradiction" if corrected else "no_conflict" if observed else "material_gap",
                            h3="matched",
                            dependence="single",
                            anchor=reply if answered else "",
                        ),
                        conclusion=dict(
                            peer=0 if corrected else -1,
                            outcome="refuted" if corrected else "sufficient" if observed else "unresolved",
                            basis="The author corrected the initial account."
                            if corrected
                            else "Entry 81 names the event and the venue."
                            if observed
                            else "An entry linking the event to the venue is missing.",
                        ),
                    )
                ]
        else:
            shell = base(request, **kw)
            data = json.loads(shell["choices"][0]["message"]["content"])
            if schema == "era_fact_typing_v1":
                data["claim"].update(subject=name, value=city)
                data["title"] = name + " location"
            if schema == "era_fact_check_v1" and name == "Aurora" and "Aurora" in request["messages"][1]["content"]:
                data["quote"] = city
        shell["choices"][0]["message"]["content"] = json.dumps(data, ensure_ascii=False)
        return shell

    monkeypatch.setattr(model, "complete", complete)
    scope, opened, _, _ = prior.lab._open(net, "author", "Record the world premiere venue from the festival archive.")
    item = dict(
        type="fact",
        status="observed_success",
        goal="Record the world premiere venue",
        when="For the first public screening",
        action="Read my handwritten note",
        result=statement,
        check="My note contains this sentence. The original entry has not been supplied.",
        limits="Only the world premiere",
        evidence=statement,
    )
    req = dict(
        scope,
        action="report",
        operation="notice",
        outcome="success",
        result="Transcribed my note",
        journal=statement,
        positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[item]),
    )
    calls.clear()
    challenge = net.dispatch("client", req)
    assert not challenge["admitted"] and challenge["questions"], challenge
    assert "Lima" not in str(challenge) and seed not in str(challenge)
    count = len(calls)
    assert net.dispatch("client", req) == challenge and len(calls) == count
    answer = dict(deepcopy(req), clarification_id=challenge["clarification_id"])
    if reply == "unknown":
        answer["clarification_answer"] = "unknown"
    else:
        answer["positive_experience"]["items"][0]["check"] = reply
        answer["journal"] += "\n" + reply
    # Even a legacy caller cannot change the active owner's admission policy.
    assert net.owner.memory_mode == "bastion"
    if mode == "soft":
        with pytest.raises(RequestError, match="unexpected_field"):
            net.dispatch("client", dict(answer, memory_mode="soft"))
        assert len(calls) == count
    final = net.dispatch("client", answer)
    count = len(calls)
    net = prior.lab._owner(profile[0])
    assert net.dispatch("client", answer) == final and len(calls) == count
    state = (
        "published"
        if final["admitted"]
        else "rejected"
        if final.get("fa_decisions") and final["fa_decisions"][0]["decision"] == "reject"
        else final["fact_states"][0]["state"]
    )
    row = dict(
        key=key,
        mode=mode,
        claim=statement,
        first=challenge["fact_states"],
        questions=[q["question"] for q in challenge["questions"]],
        answer=reply,
        state=state,
        reviewed=len(memory),
        memory=memory,
        followups=[q["question"] for q in final.get("questions", [])],
        pending=[x["state"] for x in fact_pending.entries(net)],
        calls=calls.copy(),
    )
    source = prior.lab._open(net, "after", prior._QUERY)[3]
    assert source["fact_status"] == "confirmed" and source["advisories"][0]["id"] == seed
    row["original"] = source["advisories"][0]["body"]
    extra = prior.lab._open(net, "another", _QUERY.format(name="Aurora"))[3]
    row["new"] = [a["body"] for a in extra["advisories"]]
    return row


@pytest.mark.parametrize("key", CASES)
@pytest.mark.parametrize("mode", ["soft", "bastion"], ids=["legacy-context-cannot-override-owner", "bastion"])
def test_author_interview(profile, monkeypatch, mode, key):
    with decision_mode(mode):
        row = exercise(profile, monkeypatch, mode, key)
    expected = dict(a="rejected", b="rejected", c="rejected", d="rejected", e="rejected", f="rejected", g="published", h="published")
    assert row["calls"].count("era_strict_decision_v1") == 1
    assert row["state"] == expected[key], row
    assert row["reviewed"] == 2
    assert bool(row["new"]) == (key in ("g", "h"))
    if row["state"] == "rejected":
        assert not row["followups"] and row["pending"] == []
    if row["state"] == "published":
        assert "Porto" in row["new"][0] and not row["pending"]
    if key in ("e", "f", "g", "h"):
        assert "era_fact_inquiry_v1" not in row["calls"]
