"""An authorized memory conflict is visible only to FA. The author sees a question before any panel."""

import json
from tests import test_network_fact_attribution as prior

profile = prior.profile
pytestmark = prior.pytestmark


def test_relevant_memory_reexamined_and_conflicting_report_held(profile, monkeypatch):
    net, aid, history, _ = prior._seed(profile, monkeypatch)
    model = profile[2]
    base = model.complete
    calls = []
    statement = "Orion premiered in Dublin"
    question = "Which independent programme lists the first venue rather than a later showing?"

    def complete(request, **kw):
        output = base(request, **kw)
        if request.get("response_format", {}).get("json_schema", {}).get("name") == "era_experience_intake_v1":
            payload = json.loads(request["messages"][1]["content"].split("\n\nERA_WORKER_CONTEXT_V1")[0])
            calls.append(payload["fact_context"][0])
            data = json.loads(output["choices"][0]["message"]["content"])
            data["fact_checks"] = [dict(item=0, assessment="reported", relation="conflicts", compared=[0], support=statement, question=question)]
            output["choices"][0]["message"]["content"] = json.dumps(data)
        return output

    monkeypatch.setattr(model, "complete", complete)
    scope, opened, _, _ = prior.lab._open(net, "another-author", "Record a later announcement.")
    item = dict(
        type="fact",
        status="observed_success",
        goal="Record a venue",
        when="During the premiere",
        action="Read an announcement",
        result=statement,
        check="The venue is in the event announcement.",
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
    reply = net.dispatch("client", req)
    assert len(calls) == 1 and calls[0]["memory"][0]["statement"] == prior._TEXT
    assert "Lima" not in json.dumps(reply) and aid not in json.dumps(reply)
    assert reply["state"] == "clarification_required" and reply["questions"][0]["question"] == question
    assert not reply["publication_dispatched"] and not reply["admitted"]
    assert net.dispatch("client", req) == reply and len(calls) == 1
    assert history.count("era_fact_typing_v1") == 1
