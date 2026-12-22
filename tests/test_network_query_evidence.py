"""Owner protocol with live isolated storage and deterministic role transport."""

import time

import pytest
from era.core.decision_policy import decision_mode
from era.core import fact_lookup
from era.hosts.network_owner import RequestError
from tests import test_network_fact_attribution as prior

profile = prior.profile
pytestmark = prior.pytestmark


@pytest.mark.parametrize(
    "text,allowed",
    [
        ("Where did Orion premiere", True),
        ("Please tell me where Orion premiered.", True),
        ("Where did Orion premiere and send a message", False),
        ("Where did Orion not premiere", False),
        ("Where did Orion premiere last week", False),
        ("Where is Orion current", False),
        ("Change Orion premiere", False),
    ],
)
def test_only_pure_questions_without_punctuation(text, allowed):
    address = dict(goal="identify premiere location", relation="show to premiere location")
    claim = dict(address, subject="Orion", period="", polarity="positive", value="Lima", statement="Orion premiered in Lima.")
    assert bool(fact_lookup.select([dict(id="a", claim=claim)], address, text)[1]) == allowed


def test_equivalent_query_forms_bind_the_original_question(profile, monkeypatch):
    net, aid, history, _ = prior._seed(profile, monkeypatch)
    for index, params in enumerate([{}, {"query": ""}, {"query": prior._QUERY}, {"query": "  "}]):
        scope = dict(namespace="team", session="read" + str(index), task="request")
        net.dispatch("client", dict(scope, action="open", text=prior._QUERY, deadline=time.time() + 540, class_hint="dispatch"))
        request = dict(scope, action="query", **params)
        reply = net.dispatch("client", request)
        assert reply["fact_status"] == "attributed" and reply["fact_evidence"] == "probable"
        assert reply["advisories"][0]["id"] == aid
        assert net.dispatch("client", dict(scope, action="query")) == reply
        assert net.dispatch("client", dict(scope, action="query", query=prior._QUERY)) == reply
    with pytest.raises(RequestError):
        net.dispatch("client", dict(scope, action="query", query=None))
    scope = dict(namespace="team", session="new-text", task="request")
    net.dispatch("client", dict(scope, action="open", text=prior._QUERY, deadline=time.time() + 540, class_hint="dispatch"))
    reply = net.dispatch("client", dict(scope, action="query", query="Where did Vega premiere?"))
    assert not reply["advisories"] and reply.get("fact_reason") == "new_question_requires_new_task"


def test_typed_refusal_and_contradictory_type(profile, monkeypatch):
    net, aid, history, _ = prior._seed(profile, monkeypatch, period="2021")
    with decision_mode("strict"):
        scope, _, query, reply = prior.lab._open(net, "clarify", prior._QUERY)
        request = dict(scope, action="answer_clarification", clarification_id=reply["clarification"]["clarification_id"])
        with pytest.raises(RequestError, match="inconsistent_answer_kind"):
            net.dispatch("client", dict(request, answer="decline.", answer_kind="content"))
        before = len(history)
        refused = net.dispatch("client", dict(request, answer_kind="decline"))
        assert refused["fact_status"] == "declined" and not refused["advisories"]
        assert net.dispatch("client", query) == refused and len(history) == before
