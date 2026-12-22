"""Synthetic encoder boundary, real owner, signed records, receipt pins and live revocation."""

from __future__ import annotations

from hashlib import sha256

import pytest

from era.core.situation_schema import SCOPED_POLICY, valid_catalog_evidence
from era.experience import borrows, memory
from era.foundation.runtime_io import digest
from era.hosts.experience_dialogue import _events
from tests import test_signed_catalog_groups as group

lab = group.lab
profile = lab.profile
pytestmark = lab.pytestmark
_TEXT = "Inspect the public documentation. Use only Stock and Billing."
_FIELDS = ["channels", "constraints", "coverage", "subquestions"]


def _donor(network):
    scope, opened, _, first = lab._open(network, "donor", _TEXT)
    binding = dict(task_id=opened["task_id"], agent_id=opened["agent_id"], borrow_id=first["borrow_id"])
    capture = group._capture(network, opened, binding, group._CATALOGS)
    request = dict(
        scope,
        action="report",
        operation="scoped-docs",
        outcome="failure",
        result="Incomplete",
        journal="Private attempt.",
        positive_experience=dict(context_id=opened["experience_request"]["context_id"], items=[]),
    )
    pending = network.dispatch("client", request)
    request["clarification_id"] = pending["clarification_id"]
    receipt = network.dispatch("client", request)
    assert receipt["state"] == "completed" and receipt["report_accepted"] and len(receipt["admitted"]) == 3
    key = opened["observation_scope"]["task_key"]
    record = _events(network.owner, key, "experience_review")[-1]["catalog"]
    assert record["capture_sha256"] == digest(capture) and record["review"]["state"] == "ready"
    notes = {}
    for row, item, candidate in zip(group._CATALOGS, record["items"], receipt["candidates"], strict=True):
        assert candidate["decision"] == "accepted"
        app = row.partition(".")[0]
        notes[app] = (candidate["id"], candidate["version"], item["result"] + " " + item["limits"])
    return notes


def _empty(delivery, code):
    failure = delivery["availability"]
    assert failure["error_code"] == code and failure["automatic_retry"] is False
    assert failure["status"] == "unavailable" and failure["reason"] == "protocol_failure" and valid_catalog_evidence(failure)
    assert failure.get("disagreement_fields") == (_FIELDS if code == "independent_readings_disagree" else None)
    assert delivery["artifacts"] == [] and not delivery.get("execution_plan")
    assert not delivery.get("ready_to_execute") and not delivery.get("complete_for_known_graph")
    raw = borrows.delivery_receipt(delivery["borrow_id"])
    assert raw["payload"]["artifacts"] == [] and not raw["payload"].get("advisories") and raw["payload"]["availability"] == failure
    request = raw["request"]
    assert request["eligible_versions"] == {} and request["query_enabled"] is False and request["query"] == ""
    assert all(request["refresh_snapshot"][k] == {} for k in ("versions", "hashes", "contracts", "source_sections", "weights"))
    assert request["catalog_snapshot"]
    return raw


def _issued(delivery):
    notes = delivery["advisories"]
    for row in notes:
        assert row["mode"] == "advice_only" and row["executable"] is False
        assert row["content_sha256"] == sha256(row["body"].encode()).hexdigest()
        assert all(term not in row["body"] for term in ("Private attempt", "Incomplete", "archive."))
    assert len({r["id"] for r in notes}) == len(notes)
    return {(r["id"], r["version"], r["body"]) for r in notes}


@pytest.mark.parametrize("code", ["independent_readings_disagree", "unsupported_situation"])
def test_scoped_public_applications_never_open_execution(profile, monkeypatch, code):
    create, _, model = profile
    network = lab._owner(create)
    group._type_per_app(model, monkeypatch, group._CATALOGS)
    notes = _donor(network)
    assert set(notes) == {"stock", "billing", "archive"}
    scopes = []
    mode = "normal"

    def resolve(task_text, *, task_scope, **kwargs):
        scopes.append(task_scope)
        exc = memory.SituationEncodingError(code if code == "independent_readings_disagree" else "ungrounded_subquestion_constraint")
        exc.response_sha256 = digest(["reader-a", "reader-b"])
        if code == "independent_readings_disagree":
            exc.disagreement_fields = tuple(_FIELDS)
        exc.catalog_evidence = dict(
            policy=SCOPED_POLICY,
            apps=["archive", "stock"] if mode == "wrong-app" else ["billing", "stock"],
            task_sha256=sha256(task_text.encode()).hexdigest(),
            scope_sha256=scopes[0] if mode == "reused-proof" else task_scope,
            target_review_sha256=digest(["checked-targets", task_scope]),
        )
        raise exc

    monkeypatch.setattr(memory, "resolve_situation", resolve)
    network = lab._owner(create)
    _, opened, query, delivery = lab._open(network, "recipient", _TEXT)
    assert scopes == [digest([network.namespace, network.sid, opened["task_id"]])]
    frozen = _empty(delivery, code)
    assert _issued(delivery) == {notes["stock"], notes["billing"]}
    assert delivery["ready_to_execute"] is False
    for mode, text in (("normal", _TEXT + " A different request."), ("wrong-app", _TEXT), ("reused-proof", _TEXT)):
        _, _, _, denied = lab._open(network, "recipient-" + mode, text)
        _empty(denied, code)
        assert not _issued(denied)
    count = model.counts
    for app, remaining in ((None, {"stock", "billing"}), ("billing", {"stock"}), ("stock", set())):
        if app:
            assert memory.revoke(notes[app][0], "Retire this public reference")["revoked"]
        network = lab._owner(create)
        replay = network.dispatch("client", query)
        assert replay["borrow_id"] == delivery["borrow_id"]
        assert _empty(replay, code) == frozen
        assert _issued(replay) == {notes[key] for key in remaining}
        assert len(scopes) == 4 and model.counts == count
