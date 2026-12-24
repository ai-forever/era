"""Offline owner-to-FA and pre-panel round trip. No model service is contacted."""

import json
from copy import deepcopy
from tests import test_network_fact_attribution as prior
from era.experience import memory
from era.models.model_role_transport import active_role

profile = prior.profile
pytestmark = prior.pytestmark


def test_full_dialogue(profile, monkeypatch):
    net, aid, history, _ = prior._seed(profile, monkeypatch)
    model = profile[2]
    base = model.complete
    calls = []
    statement = "Orion premiered in 2032"
    question = "Does the notice date the opening night or a later screening?"
    answer = "The festival schedule labels this as the opening night."
    roles = []

    def complete(request, **kw):
        schema = (request.get("response_format") or {}).get("json_schema", {}).get("name")
        system = request["messages"][0]["content"]
        user = request["messages"][1]["content"].split("\n\nERA_WORKER_CONTEXT_V1")[0]
        role = active_role.get()
        calls.append((role, schema))
        if schema == "era_strict_decision_v1":
            payload = json.loads(user)
            assert role == "fa" and payload["positive_experience"]["items"][0]["when"] == answer
            assert payload["fact_context"][0]["memory"][0]["statement"] == prior._TEXT
            assert answer in payload["journal"] and statement in payload["journal"]
            output = base(dict(request, messages=[{"content": "[СБОРКА]"}, {"content": ""}]), **kw)
            data = dict(
                decisions=[
                    dict(
                        item=0,
                        decision="accept",
                        reason="attributed",
                        quote=statement,
                        relation="complements",
                        compared=[0],
                        basis="The festival schedule explicitly links the year to opening night.",
                    )
                ]
            )
        elif schema in ("era_fact_inquiry_v1", "era_fact_followup_v1"):
            payload = json.loads(user)
            fake = dict(request, messages=[{"content": "[СБОРКА]"}, {"content": ""}])
            output = base(fake, **kw)
            if schema == "era_fact_inquiry_v1":
                label = system.splitlines()[1].split()[-1]
                roles.append(label)
                assert role == "judge" and payload["peers"][0]["statement"] == prior._TEXT
                if payload["history"]:
                    assert payload["item"]["when"] == answer
                    data = {"issues": []}
                else:
                    data = {"issues": [dict(field="when", issue="Distinguish opening night from later screening for " + label + ".")]}
            else:
                assert role == "fa" and len(payload["concerns"]) == 3
                data = {"when": question}
        else:
            output = base(request, **kw)
            data = json.loads(output["choices"][0]["message"]["content"])
            if schema == "era_experience_intake_v1":
                payload = json.loads(user)
                assert payload["fact_context"][0]["memory"][0]["statement"] == prior._TEXT
                data["fact_checks"] = [dict(item=0, assessment="reported", relation="complements", compared=[0], support=statement, question="")]
            if schema == "era_fact_typing_v1":
                data.update(kind="знание", claim=dict(subject="Orion", value="2032", period="", polarity="positive"), title="Premiere date")
                data["beacon"].update(address=dict(goal="identify premiere year", relation="show to premiere year", constraints=[]), pre=[])
        output["choices"][0]["message"]["content"] = json.dumps(data, ensure_ascii=False)
        return output

    monkeypatch.setattr(model, "complete", complete)
    scope, opened, _, _ = prior.lab._open(net, "another-author", "Record a later announcement.")
    item = dict(
        type="fact",
        status="observed_success",
        goal="Record a premiere year",
        when="During the premiere",
        action="Read an announcement",
        result=statement,
        check="The venue schedule dates the event.",
        limits="Premiere only",
        evidence=statement,
    )
    req = dict(
        scope,
        action="report",
        operation="second",
        outcome="success",
        journal=statement,
        result="Recorded",
        positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[item]),
    )
    calls.clear()
    response = net.dispatch("client", req)
    assert response["state"] == "clarification_required" and not response["admitted"] and not response["publication_dispatched"]
    assert len(response["questions"]) == 1 and response["questions"][0]["question"] == question
    assert aid not in str(response) and "Lima" not in str(response)
    assert [role for role, _ in calls] == ["fa", "judge", "judge", "judge", "fa"]
    assert net.dispatch("client", req) == response and len(calls) == 5
    req2 = dict(deepcopy(req), clarification_id=response["clarification_id"])
    req2["positive_experience"]["items"][0]["when"] = answer
    req2["journal"] += "\n" + answer
    result = net.dispatch("client", req2)
    assert result["state"] == "completed" and result["report_accepted"]
    # The author's answer goes to the final FA decision, then to the publication panel.
    assert roles == ["strict", "practical", "context"]
    assert calls[5] == ("fa", "era_strict_decision_v1")
    assert [role for role, _ in calls[6:] if role == "judge"] == ["judge"] * 3
    assert result["fa_decisions"] == [dict(item=0, decision="accept", reason="attributed")]
    (decision,) = result["candidates"]
    assert decision["panel_called"] and decision["novelty"] == "related"
    assert decision["decision"] == "accepted" and len(result["admitted"]) == 1
    card = memory.artifact_view(result["admitted"][0]["id"])
    assert statement in card["body"] and answer in card["body"] and aid != card["id"]
    n = len(calls)
    assert net.dispatch("client", req2) == result and len(calls) == n
