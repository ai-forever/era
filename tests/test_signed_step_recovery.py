"""A signed successful step in a failed assignment survives restart, never revocation."""

from __future__ import annotations

import hashlib
import json
import time

from era.core import worker_report
from era.experience import borrows, host_steps, memory, practice
from era.foundation import config
from era.foundation.runtime_io import digest
from era.hosts.host_signing import sign_host_event
from era.storage import database
from era.storage.memory_snapshots import SnapshotRows
from tests import test_network_receipt_recovery as lab

profile = lab.profile
pytestmark = lab.pytestmark

_TASK = "Review outstanding invoices and prepare an audit summary."
_STEP = dict(step=4, operation="GET /billing/invoices", status=200, shape="list", nonempty=True)


def _owner(create):
    network = create()
    network.owner.config.update(collect_experience=True, recall_advice=True)
    return network


def _open(network, name, text=_TASK):
    scope = dict(namespace="team", session=name, task=name)
    opened = network.dispatch("client", dict(scope, action="open", text=text, deadline=time.time() + 540, class_hint="dispatch"))
    query = dict(scope, action="query")
    return scope, opened, query, network.dispatch("client", query)


def _publish(network, *, signed):
    scope, opened, _, delivery = _open(network, "donor")
    assert not delivery["artifacts"] and not delivery["advisories"]
    if signed:
        binding = dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=delivery["borrow_id"])
        observed = host_steps.summarize(binding, [_STEP])
        event = dict(opened["observation_scope"], event_id="invoice-check", observation=observed)
        proof = sign_host_event(network.owner.host_key_path, event)
        assert not network.owner.accept_host_event(proof)["replayed"]
    citation = "Step 4: GET /billing/invoices returned HTTP 200 and I inspected the list."
    lesson = dict(
        type="check",
        status="observed_success",
        goal="Inspect outstanding invoices",
        when="Preparing an audit summary",
        action="Step 4: GET /billing/invoices",
        result="The response contained an invoice list.",
        check="Inspected the returned list.",
        limits="Only the open account was inspected.",
        evidence=citation,
    )
    article = dict(context_id=opened["experience_request"]["context_id"], items=[lesson])
    journal = citation + " Private journal detail. The final audit was not completed."
    request = dict(scope, action="report", operation="audit-report", outcome="failure", result="Incomplete audit", journal=journal, positive_experience=article)
    receipt = network.dispatch("client", request)
    assert receipt["state"] == "completed" and receipt["report_accepted"] is True
    assert network.dispatch("client", request) == receipt
    (decision,) = receipt["candidates"]
    (admission,) = receipt["admitted"]
    assert decision["decision"] == "accepted" and decision["index"] == 0 and decision["input_positions"] == [0]
    assert admission == {"id": decision["id"], "version": decision["version"]}
    (body,) = worker_report.proposals(article, article["context_id"], journal)
    assert decision["candidate_sha256"] == digest(body)
    stored = memory.artifact_view(admission["id"])
    assert stored["body"] == body and stored["version"] == admission["version"]
    assert stored["source_task_id"] == opened["task_id"] and stored["author_id"] == opened["agent_id"]
    assert stored["status"] == config.ST_VERIFIED and not stored["retired"]
    native = network.owner.service.session_task(network.sid, opened["observation_scope"]["task_key"])
    assert native["state"] == "published" and native["report"]["outcome"] == "failure"
    return receipt, stored


def _snapshot(sid):
    with database.atomic() as connection:
        return SnapshotRows(connection).payload(sid)


def test_failed_task_verified_step_exact_repeat_restart_and_revoke(profile):
    create, _, model = profile
    network = _owner(create)
    model.seed = ("invoice", "inspect invoices", [], [], "")
    receipt, card = _publish(network, signed=True)
    aid, version = card["id"], card["version"]
    sid = memory.snapshot("After the incomplete audit")
    saved = _snapshot(sid)
    assert any(r["id"] == aid and not r["retired"] and r["status"] == card["status"] for r in saved["artifacts"])

    # No exact executable address for the whole assignment. Only a narrower
    # historical observation is potentially useful to the next external worker.
    model.plan = {"goal": "prepare audit"}
    network = _owner(create)
    assert _snapshot(sid) == saved
    assert network.dispatch("client", lab._request("audit-report")) == receipt
    scope, _, query, first = _open(network, "reader")
    assert not first["artifacts"] and not first.get("execution_plan")
    assert first["ready_to_execute"] is False and first["complete_for_known_graph"] is False
    (hint,) = first["advisories"]
    assert (hint["id"], hint["version"]) == (aid, version)
    assert hint["mode"] == "advice_only" and hint["executable"] is False
    assert "previous incomplete task" in hint["body"] and "step 4 received HTTP 200 for GET /billing/invoices" in hint["body"]
    assert "does not establish any effect" in hint["body"]
    assert all(text not in json.dumps(hint) for text in ("Private journal", "invoice list", "Evidence journal", "Incomplete audit", "open account"))
    assert hint["content_sha256"] == hashlib.sha256(hint["body"].encode()).hexdigest()

    bid = first["borrow_id"]
    pinned = borrows.delivery_receipt(bid)["request"]["refresh_snapshot"]
    assert pinned["versions"][aid] == version and pinned["hashes"][aid] == practice.content_hash(card)
    calls = model.counts
    assert network.dispatch("client", query) == first
    network = _owner(create)
    assert network.dispatch("client", query) == first and model.counts == calls
    assert borrows.delivery_receipt(bid)["request"]["refresh_snapshot"] == pinned

    # Withdrawal invalidates both warm and cold replay. The original snapshots
    # and admission receipt remain historical evidence, not an authorization.
    assert memory.revoke(aid, "withdraw the prior observation")["revoked"]
    for restart in (False, True):
        if restart:
            network = _owner(create)
        current = network.dispatch("client", query)
        assert current["borrow_id"] == bid and not current["advisories"] and not current["artifacts"]
        assert not current.get("execution_plan") and not current.get("ready_to_execute")
        assert borrows.delivery_receipt(bid)["request"]["refresh_snapshot"] == pinned
        assert _snapshot(sid) == saved
        assert network.dispatch("client", lab._request("audit-report")) == receipt
        assert model.counts == calls
    network.dispatch("client", dict(scope, action="close"))
    fresh, _, _, denied = _open(network, "later")
    assert not denied["artifacts"] and not denied["advisories"]
    network.dispatch("client", dict(fresh, action="close"))


def test_same_worker_claim_without_signed_event_cannot_supply_a_step(profile):
    create, _, model = profile
    network = _owner(create)
    model.seed = ("invoice", "inspect invoices", [], [], "")
    _publish(network, signed=False)
    model.plan = {"goal": "prepare audit"}
    network = _owner(create)
    scope, _, query, first = _open(network, "reader")
    assert not first["artifacts"] and not first["advisories"]
    assert network.dispatch("client", query) == first
    network.dispatch("client", dict(scope, action="close"))
