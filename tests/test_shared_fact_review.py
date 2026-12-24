"""Positive and negative controls for isolated, two-role observation review."""

import json
import time

import pytest

from era.core.decision_policy import decision_mode
from era.core.evidence_policy import minimum_evidence
from era.experience import memory
from era.hosts import fact_shared_review as review
from era.hosts.fact_sharing import share_facts
from . import test_network_fact_attribution as facts

profile = facts.profile
pytestmark = facts.pytestmark


@pytest.mark.parametrize("second", ["yes", "no", "altered"])
def test_shared_observation_review(profile, monkeypatch, second):
    _, acl, model = profile
    grants = json.loads(acl.read_text())
    grants["clients"]["client"]["permissions"].append("shared_facts_author")
    grants["clients"]["guest"] = dict(namespace="team", client="other", agent="worker2", permissions=["read", "shared_facts"])
    acl.write_text(json.dumps(grants))
    rule = dict(namespace="team", author_class="dispatch", reader_class="library.reader")
    with share_facts(**rule):
        net, aid, _, _ = facts._seed(profile, monkeypatch)
        original = model.complete
        calls = []

        def provide(request, **kw):
            schema = (request.get("response_format") or {}).get("json_schema", {}).get("name")
            if schema == "era_shared_observation_v1":
                calls.append(json.loads(request["messages"][1]["content"]))
                assert "Private detail" not in str(calls)
                output = original(dict(request, messages=[dict(content="[СБОРКА]"), dict(content="")]), **kw)
                data = dict(decision="yes", issue="none", quote=facts._TEXT)
                if len(calls) == 2:
                    if second == "no":
                        data = dict(decision="no", issue="attribute", quote="")
                    elif second == "altered":
                        data["quote"] = "Lima"
            else:
                output = original(request, **kw)
                if schema != "beacon_situation_encoding_v4":
                    return output
                data = json.loads(output["choices"][0]["message"]["content"])
                data.update(goal="identify debut city", relation="production to debut city")
            output["choices"][0]["message"]["content"] = json.dumps(data)
            return output

        monkeypatch.setattr(model, "complete", provide)

        def read(name, question):
            scope = dict(namespace="team", session=name, task=name)
            net.dispatch("guest", dict(scope, action="open", deadline=time.time() + 540, class_hint="library.reader", text=question))
            query = dict(scope, action="query")
            return net.dispatch("guest", query), query

        q = "What city hosted Orion when it premiered?"
        with decision_mode("strict"):
            with minimum_evidence("confirmed"):
                assert not read("threshold", q)[0]["advisories"]
            assert not read("other", q.replace("Orion", "Orionx"))[0]["advisories"]
            assert not calls
            reply, query = read("valid", q)
            assert len(calls) == 2 and calls[0] == calls[1] and calls[0]["question"] == q
            assert not reply["artifacts"] and not reply.get("ready_to_execute")
            if second == "yes":
                (advisory,) = reply["advisories"]
                assert reply["ready_to_execute"] is False
                assert advisory["id"] == aid
                assert advisory["body"].endswith(facts._TEXT) and "unverified" in advisory["body"]
                assert reply["fact_status"] == "attributed" and not advisory["executable"]
            else:
                assert not reply["advisories"] and reply["fact_decision"] == "no" and "Lima" not in str(reply)
            assert net.dispatch("guest", query) == reply and len(calls) == 2
            memory.revoke(aid, "withdrawn")
            assert not net.dispatch("guest", query)["advisories"] and len(calls) == 2


def test_reordered_observation():
    statement = "At Talos the Summer mill depth on the inner channel was 83 mm"
    claim = dict(
        subject="Summer mill", value="83", statement=statement, period="", polarity="positive", goal="identify channel depth", relation="mill to channel depth"
    )
    q = "For the inner channel of the mill at Talos in Summer, give the depth in mm, number only."
    assert review._matches(q, claim, statement)
    for old, new in (
        ("mm", "cm"),
        ("Talos", "Talosx"),
        ("Summer", "Autumn"),
        ("mill", "orchard"),
        ("inner", "outer"),
        ("depth", "depth and temperature"),
        ("give", "delete"),
        ("give", "do not give"),
    ):
        assert not review._matches(q.replace(old, new), claim, statement + ". Another mill at Talosx had 83 mm.")
    assert not review._matches(q, claim, statement.replace("83", "82"))
    assert not review._matches(q, dict(claim, polarity="negative"), statement)


def test_nomination_requires_isolation_and_source():
    statement = "At Selene the second cargo ticket was AB5"
    claim = dict(subject="Selene", value="AB5", statement=statement, period="", polarity="positive", goal="identify ticket", relation="cargo to ticket")
    card = dict(quote=statement, claim=claim, shared_observation=True, source_check="checked", has_requirements=False)
    q = "Which ticket for cargo two was recorded at Selene?"
    s = dict(encoding_evidence=dict(claim_policy="independent-instruction-v1"), goal="identify freight code", relation="ticket to freight code")
    task = dict(envelope=dict(text=q), situation=s)
    r = dict(versions={"a": {}}, field="")
    with decision_mode("soft"):
        assert not review.nominate([card], task, r)
    with decision_mode("strict"):
        assert review.nominate([card], task, r)
        for override in (dict(source_check=None), dict(shared_observation=False), dict(has_requirements=True), dict(comparison_only=True)):
            assert not review.nominate([dict(card, **override)], task, r)
        assert not review.nominate([card, card], task, r)
        assert not review.nominate([card], task, dict(r, versions={"a": {}, "b": {}}))
        assert not review.nominate([card], dict(task, situation=dict(s, constraints=["accounting"])), r)
