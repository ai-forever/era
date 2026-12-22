"""Require the selected proof level both on delivery and on cached replay."""

import time

from era.core.evidence_policy import minimum_evidence
from era.foundation.runtime_io import digest
from era.hosts import fact_context, fact_origins
from tests import test_network_fact_attribution as prior

profile = prior.profile
pytestmark = prior.pytestmark


def test_threshold_and_replay(profile, monkeypatch):
    net, aid, _, _ = prior._seed(profile, monkeypatch)

    def read(who):
        return prior.lab._open(net, who, prior._QUERY)[2:]

    query, reply = read("consumer1")
    assert reply["fact_status"] == "attributed"
    with minimum_evidence("supported"):
        assert not net.dispatch("client", query).get("advisories")
        assert not read("consumer2")[1].get("advisories")
        now = time.time()

        def verify(root, **kwargs):
            fact_origins.register(net, prior._TEXT, prior._TEXT, root_sha256=digest(root), observed_at=now - 5, valid_until=now + 1800, **kwargs)

        verify("a")
        single = read("consumer3")[1]
        assert single["fact_status"] == "attributed" and single["advisories"][0]["id"] == aid
        with minimum_evidence("confirmed"):
            assert not read("consumer4")[1].get("advisories")
            verify("b", observation="Separate scanned programme lists the premiere of Orion in Lima.")
            assert read("consumer5")[1]["fact_status"] == "confirmed"


def test_research_scope(profile, monkeypatch):
    def card(subject, value):
        return dict(id=subject, version=1, claim=dict(subject=subject, value=value, statement=f"{subject} is in {value}."))

    monkeypatch.setattr(fact_context, "collect", lambda *args, **kw: ([card("Lima", "Peru"), card("Helsinki", "Finland")], {}))
    monkeypatch.setattr(fact_context.fact_origins, "for_statement", lambda *a: [])
    monkeypatch.setattr(fact_context.weights, "author_score", lambda agent, topic: 0.75 if (agent, topic) == ("a", "ops") else 0)
    task = dict(agent_id="a", borrow_id="b", envelope=dict(class_hint="ops.ship"))
    result = fact_context.research(None, "key", task, dict(result="Orion premiered in 2005"), [dict(subject="Orion", value="Lima")])
    assert result["author"] == dict(topic="ops", effective=0.75)
    assert not result["origins"]
    assert [r["statement"] for r in result["related"]] == ["Lima is in Peru."]
