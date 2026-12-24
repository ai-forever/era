"""One signed host step may contain several public catalogues. Pin and issue their cards separately."""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from copy import deepcopy

import pytest

from era.core import worker_report
from era.experience import catalog_experience, host_steps, memory
from era.foundation.runtime_io import digest
from era.hosts.experience_dialogue import _events
from era.hosts.host_signing import sign_host_event
from tests import test_catalog_host_evidence as catalog
from tests import test_catalog_disagreement as disagreement
from tests import test_signed_read_replay as reads

lab = disagreement.lab
profile = lab.profile
pytestmark = lab.pytestmark

# Telemetry order intentionally differs from the canonical order used for the group digest.
_CATALOGS = ("stock.list_prices,stock.show_price", catalog.GET["catalog"], "archive.list_files")
_EXTENDED = (_CATALOGS[0], "events.list_events", _CATALOGS[2], "orders.show_orders", "delivery.show_packages", catalog.GET["catalog"])
_PRICE = dict(step=2, operation="GET /stock/prices", status=200, shape="list", nonempty=True, read_method="stock.list_prices")


def _batch(catalogs):
    group = hashlib.sha256("|".join(sorted(catalogs)).encode()).hexdigest()
    return [dict(catalog.GET, catalog=value, catalog_group=group) for value in catalogs]


def _capture(network, opened, binding, catalogs):
    batch = _batch(catalogs)
    capture = host_steps.summarize(binding, [*batch, _PRICE, reads._LIST, reads._SHOW])
    rows = capture["rows"]
    assert rows == [dict(row, count=1) for row in [*batch, _PRICE, reads._LIST, reads._SHOW]]
    assert host_steps.checked(binding, capture) == capture
    event = dict(opened["observation_scope"], event_id="public-batch", observation=capture)
    key = network.owner.host_key_path
    proof = sign_host_event(key, event)

    # The digest covers even a sibling without subsequent reads. Service validation
    # must reject malformed projections before binding any part of the batch.
    omitted = rows[:2] + rows[3:]
    replaced = [*rows[:2], dict(rows[2], catalog="archive.show_record"), *rows[3:]]
    unrelated = [*rows[:2], dict(_PRICE, step=1, count=1), *rows[2:]]
    del unrelated[2]["read_method"]
    for invalid_rows in (omitted, replaced, unrelated):
        invalid = dict(event, observation=dict(capture, rows=invalid_rows))
        with pytest.raises(ValueError, match="host_steps_ambiguous_catalog"):
            network.owner.accept_host_event(sign_host_event(key, invalid))
    # The full signed envelope also fixes order, independently of the sorted group hash.
    reordered = deepcopy(proof)
    ordered = reordered["body"]["observation"]["rows"]
    ordered[0], ordered[1] = ordered[1], ordered[0]
    with pytest.raises(PermissionError, match="host_event_signature_invalid"):
        network.owner.accept_host_event(reordered)

    receipt = network.owner.accept_host_event(proof)
    assert receipt["receipt_signature"] and not receipt["replayed"]
    assert network.owner.accept_host_event(proof)["replayed"]
    return capture


def _type_per_app(model, monkeypatch, catalogs):
    """Use only the Local transport. Each proposed card gets its own functional address."""
    complete = model.complete
    apps = [s.partition(".")[0] for s in catalogs]

    def respond(request, *, deadline, is_active):
        response = complete(request, deadline=deadline, is_active=is_active)
        system, user = [m["content"] for m in request["messages"][:2]]
        if "[ТИПИЗАЦИЯ]" in system:
            (app,) = [a for a in apps if f"Locate documented read operations for {a}." in user]
            message = response["choices"][0]["message"]
            answer = json.loads(message["content"])
            goal = f"locate {app} documentation"
            answer.update(title=goal, topic=goal)
            answer["beacon"]["address"]["goal"] = goal
            answer["beacon"]["pre"] = [
                dict(fact="source.app.id", op="eq", value=app),
                dict(fact="public API catalogue endpoint", op="eq", value="GET /api_docs/api_descriptions"),
            ]
            message["content"] = json.dumps(answer)
        return response

    monkeypatch.setattr(model, "complete", respond)


def _publish(network, catalogs):
    scope, opened, _, first = lab._open(network, "donor", disagreement._TASK)
    assert not first["advisories"] and not first["artifacts"]
    binding = dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=first["borrow_id"])
    capture = _capture(network, opened, binding, catalogs)
    blank = dict(context_id=opened["experience_request"]["context_id"], items=[])
    request = dict(
        scope, action="report", operation="group-report", outcome="failure", result="Incomplete", journal="Private attempt.", positive_experience=blank
    )
    ask = network.dispatch("client", request)
    assert ask["state"] == "clarification_required"
    request["clarification_id"] = ask["clarification_id"]
    receipt = network.dispatch("client", request)
    assert receipt["state"] == "completed" and receipt["report_accepted"] is True
    assert network.dispatch("client", request) == receipt

    key = opened["observation_scope"]["task_key"]
    native = network.owner.service.session_task(network.sid, key)
    assert native[host_steps.EVENT] == capture
    logged = _events(network.owner, key, "experience_review")[-1]
    assert logged["review"]["state"] == "declined" and logged["draft"]["positive_experience"] == blank
    record = logged["catalog"]
    assert record["review"]["state"] == "ready" and record["capture_sha256"] == digest(capture)
    # Mirror the configured policy only for the independent readback. The real owner
    # must enter its own policy scope for admission, replay and retrieval.
    with worker_report.unbounded() if network.owner.config.get("unbounded_lessons") else nullcontext():
        bodies = catalog_experience.approved(native, logged["draft"], record)
        # A partial FA review cannot stand in for the original signed batch.
        for modified in (record["items"][:2], list(reversed(record["items"]))):
            with pytest.raises(ValueError, match="catalog_evidence_mismatch"):
                catalog_experience.approved(native, logged["draft"], dict(record, items=modified))
    assert bodies == native["report"]["experience_candidates"]
    assert len(bodies) == len(receipt["admitted"]) == len(receipt["candidates"]) == len(catalogs)
    assert len({ref["id"] for ref in receipt["admitted"]}) == len(catalogs)
    refs, notes = {}, {}
    for i, (names, item, body) in enumerate(zip(catalogs, record["items"], bodies, strict=True)):
        app = names.partition(".")[0]
        candidate = receipt["candidates"][i]
        assert candidate["decision"] == "accepted" and candidate["index"] == i and candidate["input_positions"] == [i]
        ref = dict(id=candidate["id"], version=candidate["version"])
        assert ref in receipt["admitted"] and memory.artifact_view(ref["id"])["body"] == body
        assert item["evidence"].endswith(" " + digest(capture["rows"][i]))
        assert names.replace(",", ", ") in item["result"]
        assert all(other.partition(".")[0] + "." not in body for other in catalogs if other != names)
        refs[app], notes[app] = ref, item["result"] + " " + item["limits"]

    assert "Step 2 stock.list_prices" in notes["stock"]
    assert "Step 3 billing.list_invoices (HTTP 200, list) → Step 5 billing.show_invoice" in notes["billing"]
    assert "documentation only" in notes["archive"] and "Observed nonempty reads" not in notes["archive"]
    return first["borrow_id"], refs, notes


def _confirmed_catalog_read(delivery, audit, refs):
    """The FA retains the explicitly cited source without authorizing execution."""
    assert delivery["fa_read"] == "fa" and not delivery.get("availability")
    if delivery["advisories"]:
        assert delivery["ready_to_execute"] is False and delivery["complete_for_known_graph"] is False
    else:
        # A fresh request after revocation has no delivery envelope at all.
        assert delivery["delivery_decision"] == "no" and not delivery.get("ready_to_execute")
    packet, verdict = audit.decisions[-1]
    assert packet["request"] == disagreement._TASK and packet["disagreement_fields"] == disagreement._SOURCE
    assert packet["eligible_readings"] == ["fa"] and verdict["decision"] == "fa"
    assert packet["fa"]["requested_sources"] and not packet["verifier"]["requested_sources"]
    frozen = disagreement._empty_execution(delivery)
    situation = frozen["request"]["situation"]
    audit.assert_bound(situation)
    assert [s["name"] for s in situation["encoding_evidence"]["review"]["sources"]] == ["Billing"]
    assert situation["source_conflicts"] == {ref["id"]: ref["version"] for ref in refs}
    return frozen


@pytest.mark.parametrize("extended", [False, True], ids=["three", "six-unbounded"])
def test_signed_group_admits_each_catalog_but_only_issues_the_requested_one(profile, monkeypatch, extended):
    create, _, model = profile
    catalogs = _EXTENDED if extended else _CATALOGS

    def owner():
        network = lab._owner(create)
        network.owner.config["unbounded_lessons"] = extended
        return network

    _type_per_app(model, monkeypatch, catalogs)
    donor, refs, notes = _publish(owner(), catalogs)
    if extended:
        assert len(refs) == 6 and list(refs)[5] == "billing"
    audit = disagreement._readers(model, monkeypatch, "omit-verifier", decision="fa")
    network = owner()
    _, _, query, first = lab._open(network, "recipient", disagreement._TASK)
    assert first["borrow_id"] != donor
    assert len(audit.decisions) == 1
    frozen = _confirmed_catalog_read(first, audit, refs.values())
    (hint,) = first["advisories"]
    assert hint["mode"] == "advice_only" and hint["executable"] is False
    assert dict(id=hint["id"], version=hint["version"]) == refs["billing"]
    assert hint["body"] == notes["billing"] and hint["content_sha256"] == hashlib.sha256(hint["body"].encode()).hexdigest()
    assert all(app + "." not in hint["body"] for app in refs if app != "billing")
    assert "Private attempt" not in hint["body"] and "Incomplete" not in hint["body"]
    calls = model.counts
    for withdrawn in (None, "stock", "billing"):
        if withdrawn:
            assert memory.revoke(refs[withdrawn]["id"], "Withdraw one catalogue")["revoked"]
        for restart in (False, True):
            if restart:
                network = owner()
            replay = network.dispatch("client", query)
            assert replay["borrow_id"] == first["borrow_id"] and disagreement._empty_execution(replay) == frozen
            assert model.counts == calls
            if withdrawn == "billing":
                assert not replay["advisories"]
            else:
                assert replay == first
    _, _, _, fresh = lab._open(network, "after-withdrawal", disagreement._TASK)
    assert fresh["borrow_id"] != first["borrow_id"] and not fresh["advisories"]
    assert len(audit.decisions) == 2
    _confirmed_catalog_read(fresh, audit, [ref for app, ref in refs.items() if app not in ("stock", "billing")])
