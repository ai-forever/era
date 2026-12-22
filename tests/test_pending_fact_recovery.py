"""Exercise late evidence over genuine network reports and fresh PostgreSQL owners."""

import json
import time

from era.foundation.runtime_io import digest
from era.hosts import fact_origins, fact_pending
from tests import test_network_fact_attribution as prior

profile = prior.profile
pytestmark = prior.pytestmark
_TEXT = prior._TEXT


def _pending(profile, monkeypatch, preverified=False):
    create, acl, model = profile
    net = prior.lab._owner(create)
    seen = []
    base = model.complete

    def provide(request, **kw):
        schema = (request.get("response_format") or {}).get("json_schema", {}).get("name")
        output = base(request, **kw)
        data = json.loads(output["choices"][0]["message"]["content"])
        if schema == "era_experience_intake_v1":
            context = json.loads(request["messages"][1]["content"].split("\n\nERA_WORKER_CONTEXT_V1")[0])["fact_context"][0]
            seen.append(context)
            ok = bool(context["verified_origins"])
            data["fact_checks"] = [
                dict(
                    item=0,
                    assessment="reported" if ok else "restated",
                    relation="none",
                    compared=[],
                    support=_TEXT if ok else "",
                    question="" if ok else "Which programme records the venue?",
                    findings=dict(h1="direct" if ok else "bare", h2="no_conflict", h3="matched", dependence="single", anchor=""),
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
    if preverified:
        assert _register(net) == []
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
        journal=_TEXT,
        result="Recorded",
        positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[item]),
    )
    reply = net.dispatch("client", request)
    if not preverified:
        assert reply["state"] == "clarification_required" and not reply["admitted"] and reply["fact_states"] == [dict(item=0, state="pending")]
        assert net.dispatch("client", request) == reply and len(seen) == 1
    return net, request, seen, reply


def _register(net, statement=_TEXT, quote=_TEXT):
    return fact_origins.register(net, statement, quote, root_sha256=digest("programme"), observed_at=time.time() - 10, valid_until=time.time() + 1800)


def test_late_origin_rechecks_the_exact_draft_without_a_new_worker_report(profile, monkeypatch):
    net, request, seen, reply = _pending(profile, monkeypatch)
    assert len(fact_pending.entries(net)) == 1
    assert not prior.lab._open(net, "before", prior._QUERY)[3]["advisories"]
    assert _register(net, statement="Orion premiered in Dublin") == []
    assert _register(net, quote="Another quote.") == []
    assert len(seen) == 1
    net = prior.lab._owner(profile[0])
    assert len(fact_pending.entries(net)) == 1
    (receipt,) = _register(net)
    assert receipt["state"] == "completed" and len(receipt["admitted"]) == 1
    assert [row["verified_origins"] for row in seen] == [0, 1]
    assert not fact_pending.entries(net)
    assert net.dispatch("client", dict(namespace="team", action="receipt", operation="announcement")) == receipt
    assert _register(net) == [] and len(seen) == 2
    before = prior.lab._open(net, "after", prior._QUERY)[3]
    assert before["fact_status"] == "attributed" and len(before["advisories"]) == 1
    assert fact_origins.withdraw(net, _TEXT, _TEXT, root_sha256=digest("programme"))
    assert not prior.lab._open(net, "withdrawn", prior._QUERY)[3]["advisories"]


def test_preverified_observation_revoked_before_read(profile, monkeypatch):
    net, _, seen, receipt = _pending(profile, monkeypatch, True)
    assert len(receipt["admitted"]) == 1 and seen[0]["verified_origins"] == 1
    assert fact_origins.withdraw(net, _TEXT, _TEXT, root_sha256=digest("programme"))
    assert not prior.lab._open(net, "withdrawn", prior._QUERY)[3]["advisories"]


def test_never_auto_publish_after_grant_revocation(profile, monkeypatch):
    net, _, seen, _ = _pending(profile, monkeypatch)
    profile[1].write_text(json.dumps(dict(clients={})))
    (receipt,) = _register(net)
    assert receipt == dict(state="access_denied", admitted=[]) and len(seen) == 1


def test_closed_or_withdrawn_report_cannot_be_revived(profile, monkeypatch):
    net, request, seen, _ = _pending(profile, monkeypatch)
    net.dispatch("client", dict(namespace=request["namespace"], action="close", session=request["session"], task=request["task"]))
    (receipt,) = _register(net)
    assert receipt == dict(state="resubmission_required", admitted=[]) and len(seen) == 1
    assert not fact_pending.entries(net)[0]["context_active"]


def test_voluntary_withdrawal_clears_the_backlog(profile, monkeypatch):
    net, request, seen, reply = _pending(profile, monkeypatch)
    request["positive_experience"]["items"] = []
    response = net.dispatch("client", dict(request, clarification_id=reply["clarification_id"]))
    assert not response["admitted"] and not fact_pending.entries(net)
    assert _register(net) == [] and len(seen) == 1
