"""An unknown answer grants one review of the unchanged draft, never extra evidence."""

import json

import pytest

from era.core.decision_policy import decision_mode
from era.hosts import fact_pending
from era.hosts.network_owner import RequestError
from tests import test_network_fact_attribution as prior

profile = prior.profile
pytestmark = prior.pytestmark
_TEXT = prior._TEXT
_DETAIL = "The opening night ticket stub lists Lima Municipal Theatre, row nine."


def _interview(profile, monkeypatch, *, detail=True, conflict=False):
    create, _, model = profile
    net = prior.lab._owner(create)
    seen = []
    base = model.complete

    def provide(request, **kw):
        schema = (request.get("response_format") or {}).get("json_schema", {}).get("name")
        if schema == "era_fact_followup_v1":
            pytest.fail("Unknown must not request another question from FA")
        if schema == "era_strict_decision_v1":
            payload = json.loads(request["messages"][1]["content"].split("\n\nERA_WORKER_CONTEXT_V1")[0])
            assert payload["final_review"] and payload["previous"] and payload["journal"] == _TEXT + ("\n" + _DETAIL if detail else "")
            seen.append(True)
            yes = detail and not conflict
            output = base(dict(request, messages=[{"content": "[СБОРКА]"}, {"content": ""}]), **kw)
            output["choices"][0]["message"]["content"] = json.dumps(
                dict(
                    decisions=[
                        dict(
                            item=0,
                            decision="accept" if yes else "reject",
                            reason="attributed" if yes else "contradicted" if conflict else "unsupported",
                            quote=_TEXT if yes else "",
                            compared=[],
                            relation="none",
                            basis="The ticket supports the account." if yes else "The proposition lacks consistent evidence.",
                        )
                    ]
                )
            )
            return output
        output = base(request, **kw)
        data = json.loads(output["choices"][0]["message"]["content"])
        if schema == "era_experience_intake_v1":
            payload = json.loads(request["messages"][1]["content"].split("\n\nERA_WORKER_CONTEXT_V1")[0])
            context = payload["fact_context"][0]
            assert context["verified_origins"] == 0
            ok = "final_review" in payload
            assert payload["journal"] == _TEXT + ("\n" + _DETAIL if detail else "")
            seen.append(ok)
            data["fact_checks"] = [
                dict(
                    item=0,
                    assessment="reported" if ok else ("contradicted" if conflict else "insufficient"),
                    relation="none",
                    compared=[],
                    support=_TEXT if ok else "",
                    question="" if ok else "Which programme records the venue?",
                    findings=dict(
                        h1="direct" if ok else "missing",
                        h2="contradiction" if conflict and not ok else "no_conflict",
                        h3="matched",
                        dependence="single",
                        anchor=_DETAIL if ok and detail else "",
                    ),
                )
            ]
        if schema == "era_fact_typing_v1":
            data.update(kind="знание", claim=dict(subject="Orion", value="Lima", period="", polarity="positive"))
            data["beacon"].update(address=dict(goal="identify premiere location", relation="show to premiere location", constraints=[]), pre=[])
        if schema == "beacon_situation_encoding_v4":
            data.update(goal="identify premiere location", relation="show to premiere location")
        output["choices"][0]["message"]["content"] = json.dumps(data, ensure_ascii=False)
        return output

    monkeypatch.setattr(model, "complete", provide)
    scope, opened, _, _ = prior.lab._open(net, "source", "Record the announcement.")
    item = dict(
        type="fact",
        status="observed_success",
        goal="Record a venue",
        when="During the premiere",
        action="Read the venue announcement",
        result=_TEXT,
        check="The venue is in the event announcement.",
        limits="Premiere only",
        evidence=_TEXT,
    )
    request = dict(
        scope,
        action="report",
        operation="announcement",
        outcome="success",
        journal=_TEXT + ("\n" + _DETAIL if detail else ""),
        result="Recorded",
        positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[item]),
    )
    reply = net.dispatch("client", request)
    assert reply["state"] == "clarification_required" and reply["questions"] and not reply["admitted"]
    assert seen == [False]
    return net, dict(request, clarification_id=reply["clarification_id"], clarification_answer="unknown"), seen


def test_unknown_rechecks_an_overlooked_detail_once(profile, monkeypatch):
    with decision_mode("strict"):
        net, answer, seen = _interview(profile, monkeypatch)
        receipt = net.dispatch("client", answer)
        assert receipt["state"] == "completed" and len(receipt["admitted"]) == 1
        assert not fact_pending.entries(net)
        restarted = prior.lab._owner(profile[0])
        assert restarted.dispatch("client", answer) == receipt
        assert seen == [False, True]


@pytest.mark.parametrize("detail,conflict", [(False, False), (True, True)])
def test_unknown_cannot_supply_a_missing_detail_or_erase_a_contradiction(profile, monkeypatch, detail, conflict):
    with decision_mode("strict"):
        net, answer, seen = _interview(profile, monkeypatch, detail=detail, conflict=conflict)
        held = net.dispatch("client", answer)
        assert not held["admitted"] and not held.get("questions") and not held.get("unresolved")
        assert held["state"] == "completed" and held["fa_decisions"] == [dict(item=0, decision="reject", reason="contradicted" if conflict else "unsupported")]
        assert not fact_pending.entries(net) and not held["candidates"]
        assert net.dispatch("client", answer) == held
        assert prior.lab._owner(profile[0]).dispatch("client", answer) == held
        assert seen == [False, True]


def test_unknown_requires_strict_and_the_exact_report(profile, monkeypatch):
    with decision_mode("strict"):
        net, answer, seen = _interview(profile, monkeypatch)
        with decision_mode("soft"), pytest.raises(RequestError, match="unexpected_field"):
            net.dispatch("client", dict(answer, memory_mode="soft"))
        draft = answer["positive_experience"]
        for override in (
            dict(positive_experience=dict(draft, items=[dict(draft["items"][0], check="Revised observation")])),
            dict(journal=answer["journal"] + "\nNew testimony."),
            dict(result="Different result"),
            dict(clarification_id="b" * 64),
        ):
            with pytest.raises(RequestError):
                net.dispatch("client", dict(answer, **override))
        assert seen == [False]
        with decision_mode("soft"):
            assert net.owner.memory_mode == "bastion"
            result = net.dispatch("client", answer)
            assert len(result["admitted"]) == 1
        assert net.dispatch("client", answer) == result and seen == [False, True]
