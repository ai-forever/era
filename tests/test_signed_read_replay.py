"""A signed, typed read survives disagreement as a bounded hint, never a worker assertion."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from era.experience import borrows, catalog_experience, host_steps, memory
from era.foundation.runtime_io import digest
from era.hosts.experience_dialogue import _events
from era.hosts.host_signing import sign_host_event
from tests import test_catalog_host_evidence as catalog
from tests import test_catalog_disagreement as disagreement

lab = disagreement.lab
profile = lab.profile
pytestmark = lab.pytestmark

_LIST = dict(step=3, operation="GET /billing/invoices", status=200, shape="list", nonempty=True, read_method="billing.list_invoices")
_SHOW = dict(step=5, operation="GET /billing/invoices/{n}", status=200, shape="dict", nonempty=True, read_method="billing.show_invoice")
_RESULT = "Incomplete. Synthetic response: invoice_label=CANARY_RESPONSE."
_JOURNAL = "CANARY_JOURNAL. Step 2 billing.find_overdue(invoice_number=CANARY_INPUT) returned CANARY_VALUE."
_HIDDEN = ("CANARY_", "invoice_number", "invoice_label", "billing.find_overdue", "GET /billing/", "{n}", "Incomplete")


def _submit(owner, opened, binding, mode):
    """The host binds a single event. No raw parameters or response fields may enter it."""
    if mode == "journal":
        return None
    rows = [catalog.GET, {k: v for k, v in _LIST.items() if k != "read_method"}]
    if mode == "typed":
        # Deliberately unordered. A second read of the same method must not imply a required loop.
        rows = [dict(_LIST, step=7), _SHOW, catalog.GET, _LIST]
    capture = host_steps.summarize(binding, rows)
    event = dict(opened["observation_scope"], event_id="public-read", observation=capture)
    key = owner.owner.host_key_path
    if mode == "typed":
        for extra, error in [
            (dict(params={"invoice_number": "CANARY_INPUT"}), "host_steps_invalid_fields"),
            (dict(response={"invoice_label": "CANARY_RESPONSE"}), "host_steps_invalid_fields"),
            (dict(read_method="billing.find_overdue"), "host_steps_unbound_read_method"),
        ]:
            invalid = deepcopy(event)
            invalid["observation"]["rows"][1].update(extra)
            with pytest.raises(ValueError, match=error):
                owner.owner.accept_host_event(sign_host_event(key, invalid))
    proof = sign_host_event(key, event)
    receipt = owner.owner.accept_host_event(proof)
    assert receipt["receipt_signature"] and not receipt["replayed"]
    assert owner.owner.accept_host_event(proof)["replayed"]
    return capture


def _donate(network, mode):
    scope, opened, _, first = lab._open(network, "donor", disagreement._TASK)
    assert not first["artifacts"] and not first["advisories"]
    binding = dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=first["borrow_id"])
    capture = _submit(network, opened, binding, mode)
    blank = dict(context_id=opened["experience_request"]["context_id"], items=[])
    request = dict(scope, action="report", operation="report-read", outcome="failure", result=_RESULT, journal=_JOURNAL, positive_experience=blank)
    ask = network.dispatch("client", request)
    assert ask["state"] == "clarification_required" and ask["questions"]
    request["clarification_id"] = ask["clarification_id"]
    receipt = network.dispatch("client", request)
    assert receipt["state"] == "completed" and receipt["report_accepted"] is True
    assert network.dispatch("client", request) == receipt

    key = opened["observation_scope"]["task_key"]
    native = network.owner.service.session_task(network.sid, key)
    logged = _events(network.owner, key, "experience_review")[-1]
    assert logged["draft"]["positive_experience"] == blank and logged["review"]["state"] == "declined"
    assert native["report"]["outcome"] == "failure" and native["report"]["journal"] == _JOURNAL
    if capture is None:
        assert not logged.get("catalog") and not receipt["admitted"] and not receipt["candidates"]
        return first["borrow_id"], None, None

    assert native[host_steps.EVENT] == capture
    record = logged["catalog"]
    assert record["review"]["state"] == "ready" and record["capture_sha256"] == digest(capture)
    (item,) = record["items"]
    (body,) = catalog_experience.approved(native, logged["draft"], record)
    assert native["report"]["experience_candidates"] == [body]
    assert all(text not in body for text in _HIDDEN)
    (candidate,) = receipt["candidates"]
    (ref,) = receipt["admitted"]
    assert candidate["decision"] == "accepted" and ref == dict(id=candidate["id"], version=candidate["version"])
    assert memory.artifact_view(ref["id"])["body"] == body
    if mode == "typed":
        history = "Observed nonempty reads in order: Step 3 billing.list_invoices (HTTP 200, list) → Step 5 billing.show_invoice (HTTP 200, dict). "
        assert item["result"].startswith(history) and "Step 7" not in item["result"]
        assert "no requirement or task completion" in item["limits"]
        edited = deepcopy(record)
        edited["items"][0]["result"] += " " + _RESULT
        with pytest.raises(ValueError, match="catalog_evidence_mismatch"):
            catalog_experience.approved(native, logged["draft"], edited)
    else:
        assert "Observed nonempty reads" not in item["result"] and "documentation only" in item["limits"]
    return first["borrow_id"], ref, item["result"] + " " + item["limits"]


@pytest.mark.parametrize("mode", ["typed", "catalog", "journal"])
def test_signed_read_advice_after_decline_and_disagreement(profile, monkeypatch, mode):
    create, _, model = profile
    model.seed = ("invoice", "locate invoice documentation", [], [], "")
    disagreement._signed_conditions(model, monkeypatch)
    donor, ref, expected = _donate(lab._owner(create), mode)
    audit = disagreement._readers(model, monkeypatch, "omit-verifier", decision="fa")
    network = lab._owner(create)
    _, _, query, delivery = lab._open(network, "recipient", disagreement._TASK)
    assert delivery["borrow_id"] != donor
    calls = model.counts
    if ref is None:
        # An empty bank has no address to encode. The journal cannot seed a card or trigger a source review.
        assert not audit.readers and not audit.decisions
        assert delivery["delivery_decision"] == "no" and not delivery.get("fa_read")
        assert not delivery["advisories"] and not delivery["artifacts"] and not delivery.get("ready_to_execute")
        assert network.dispatch("client", query) == delivery
        assert lab._owner(create).dispatch("client", query) == delivery and model.counts == calls
        return
    assert [(role, bool(r["requested_sources"])) for role, r in audit.readers] == [("fa", True), ("verifier", False)]
    ((packet, verdict),) = audit.decisions
    assert packet["request"] == disagreement._TASK and packet["disagreement_fields"] == disagreement._SOURCE
    assert packet["eligible_readings"] == ["fa"] and verdict["decision"] == delivery["fa_read"] == "fa"
    assert all(text not in json.dumps(packet) for text in _HIDDEN)
    assert delivery["ready_to_execute"] is False and delivery["complete_for_known_graph"] is False
    assert delivery["delivery_decision"] == "yes" and not delivery.get("availability")
    frozen = disagreement._empty_execution(delivery)
    situation = frozen["request"]["situation"]
    audit.assert_bound(situation)
    assert [s["name"] for s in situation["encoding_evidence"]["review"]["sources"]] == ["Billing"]
    assert situation["source_conflicts"] == {ref["id"]: ref["version"]}
    (hint,) = delivery["advisories"]
    assert hint["mode"] == "advice_only" and hint["executable"] is False
    assert (hint["id"], hint["version"]) == (ref["id"], ref["version"])
    assert hint["body"] == expected and hint["content_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    assert all(text not in json.dumps(hint) for text in _HIDDEN)
    for restart in (False, True):
        if restart:
            network = lab._owner(create)
        assert network.dispatch("client", query) == delivery and model.counts == calls
    assert memory.revoke(ref["id"], "Withdraw synthetic observation")["revoked"]
    for restart in (False, True):
        if restart:
            network = lab._owner(create)
        replay = network.dispatch("client", query)
        assert replay["borrow_id"] == delivery["borrow_id"] and not replay["advisories"]
        assert disagreement._empty_execution(replay) == frozen and model.counts == calls
        assert replay["delivery_decision"] == "no"
    _, _, _, fresh = lab._open(network, "after-withdrawal", disagreement._TASK)
    assert fresh["borrow_id"] != delivery["borrow_id"] and not fresh["advisories"]
    latest = disagreement._empty_execution(fresh)
    assert len(audit.decisions) == 2 and fresh["delivery_decision"] == "no"
    audit.assert_bound(latest["request"]["situation"])


def test_signed_read_does_not_override_a_final_fa_refusal(profile, monkeypatch):
    create, _, model = profile
    model.seed = ("invoice", "locate invoice documentation", [], [], "")
    disagreement._signed_conditions(model, monkeypatch)
    _, ref, _ = _donate(lab._owner(create), "typed")
    assert ref and memory.artifact_view(ref["id"])
    # The source and a required subtask are split across the two readings.
    # A signed catalogue cannot substitute for a complete reading.
    audit = disagreement._readers(model, monkeypatch, "split-obligations", decision="reject")
    network = lab._owner(create)
    _, opened, query, denied = lab._open(network, "recipient", disagreement._TASK)
    ((packet, verdict),) = audit.decisions
    assert packet["disagreement_fields"] == disagreement._SOURCE and packet["eligible_readings"] == []
    assert verdict["decision"] == denied["fa_read"] == "reject"
    assert denied["state"] == "declined" and denied["delivery_decision"] == "no"
    assert not denied["artifacts"] and not denied["advisories"] and not denied["ready_to_execute"]
    assert "borrow_id" not in denied and not denied["automatic_retry"]
    assert all(text not in json.dumps([packet, denied]) for text in _HIDDEN)
    key = opened["observation_scope"]["task_key"]
    bid = network.owner.service.session_task(network.sid, key)["borrow_id"]
    audit.assert_blocked(borrows.delivery_receipt(bid))
    calls = model.counts
    assert network.dispatch("client", query) == denied
    assert lab._owner(create).dispatch("client", query) == denied and model.counts == calls
