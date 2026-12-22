"""Independent, scoped public catalogue evidence cannot authorize a route or application."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from era.core.situation_schema import SCOPED_POLICY, valid_catalog_evidence
from era.experience import borrows, channel_upgrade, practice
from era.foundation.runtime_io import digest
from era.hosts import advice_scope as gate, recall_advice as recall
from era.storage import database as db
from tests import test_partial_task_recall as lab

TEXT = "Read Billing and Posts. Compare the entries in Posts."
NS = "team"
SID = "network-" + digest(NS)


def failure_for(text=TEXT, scope=None, unsupported=False):
    proof = dict(
        policy=SCOPED_POLICY,
        apps=["billing", "posts"],
        task_sha256=sha256(text.encode()).hexdigest(),
        scope_sha256=scope or digest([NS, SID, "recipient"]),
        target_review_sha256=digest(["independent", "review"]),
    )
    failure = dict(
        status="unavailable",
        stage="situation_encoding",
        reason="protocol_failure",
        automatic_retry=False,
        response_sha256=digest(["raw-a", "raw-b"]),
        error_code="unsupported_situation" if unsupported else "independent_readings_disagree",
        operation_id="autonomy-address:recipient",
        catalog_evidence=proof,
    )
    if not unsupported:
        failure["disagreement_fields"] = ["channels", "constraints", "coverage", "subquestions"]
    assert valid_catalog_evidence(failure)
    return failure


@pytest.mark.parametrize("unsupported", [False, True])
def test_scoped_delivery_requires_exact_unresolved_status(unsupported):
    failure = failure_for(unsupported=unsupported)
    envelope = dict(text=TEXT)
    delivery = dict(artifacts=[], availability=failure)
    assert recall.eligible(delivery, envelope, None)
    for changes in (
        dict(stage="other"),
        dict(status="available"),
        dict(reason="other"),
        dict(automatic_retry=True),
        dict(automatic_retry=0),
        dict(error_code="rate_limit"),
        dict(response_sha256=None),
        dict(disagreement_fields=["sources"]),
        dict(disagreement_fields=[]),
        dict(disagreement_fields=["action"]),
        dict(disagreement_fields=["unresolved_discriminators"]),
    ):
        assert not recall.eligible(dict(delivery, availability=dict(failure, **changes)), envelope, None)
    for changes in (
        dict(ready_to_execute=True),
        dict(complete_for_known_graph=True),
        dict(execution_plan={"steps": ["step"]}),
        dict(historical=True),
        dict(fallback=True),
        dict(conditional_previews=[1]),
        dict(artifacts=[{}]),
        dict(clarification={"pending": True}),
    ):
        assert not recall.eligible(dict(delivery, **changes), envelope, None)
    assert not recall.eligible(delivery, dict(text=TEXT + " Changed."), None)
    assert not recall.eligible(delivery, dict(envelope, eligible_versions={}), None)
    assert not recall.eligible(delivery, envelope, "other")
    for changes in (
        dict(apps=["billing"]),
        dict(apps=["posts", "billing"]),
        dict(apps=["posts", "posts"]),
        dict(policy="other"),
        dict(scope_sha256="bad"),
        dict(target_review_sha256=None),
        dict(extra=True),
        dict(apps=["billing", "absent"]),
    ):
        changed = dict(failure, catalog_evidence=dict(failure["catalog_evidence"], **changes))
        assert not recall.eligible(dict(delivery, availability=changed), envelope, None)


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("Compare (BILLING), Posts.", True),
        (TEXT, True),
        ("Billing and MyPosts", False),
        ("Billing_test Posts", False),
        ("BillingП Posts", False),
        ("Billing Poſts", False),
        ("Billing only.", False),
    ],
)
def test_whole_ascii_application_names(text, ok):
    assert bool(gate.scoped_apps(failure_for(text), text)) is ok


def _recipient(monkeypatch, *, unsupported=False):
    failure = failure_for(unsupported=unsupported)
    original = dict(goal="", relation="", constraints=[], facts={})
    packet = dict(borrow_id="bid", availability=failure, artifacts=[], practice_protocol=practice.PROTOCOL)
    envelope = dict(text=TEXT, protocol=practice.PROTOCOL, situation=deepcopy(original))
    task = dict(state="running", agent_id="a", task_id="recipient", situation=deepcopy(original), envelope=envelope, slice=deepcopy(packet), borrow_id="bid")
    request = dict(
        task_id="recipient",
        agent_id="a",
        class_key="billing",
        practice_protocol=practice.PROTOCOL,
        query_enabled=False,
        eligible_versions={},
        query="",
        refresh_snapshot=dict(versions={}, hashes={}, weights={}, contracts={}, source_sections={}),
        situation=original,
        catalog_snapshot={"approved": [1, digest("card")]},
    )
    store = SimpleNamespace(graph_artifacts=dict, graph_links=list, section_ids=list, address_head=lambda: None)
    monkeypatch.setattr(borrows, "delivery_receipt", lambda _: dict(request=request, payload=packet))
    monkeypatch.setattr(db, "memory_rows", lambda: store)
    monkeypatch.setattr(db, "beacon_relations_records", lambda: SimpleNamespace(accepted=list))
    monkeypatch.setattr(channel_upgrade, "record", lambda *_: dict(entries={}))
    return task, request, packet, store


def _live(task, packet, namespace=NS, sid=SID):
    return gate.live_scope(task, "bid", "shop", packet["availability"], namespace=namespace, sid=sid)


@pytest.mark.parametrize("unsupported", [False, True])
def test_no_scope_inheritance_or_runtime_changes(monkeypatch, unsupported):
    task, req, packet, _ = _recipient(monkeypatch, unsupported=unsupported)
    assert _live(task, packet)["public_apps"] == ("billing", "posts")
    assert _live(task, packet, "another") is None
    assert _live(task, packet, sid="different") is None
    assert gate.live_scope(task, "bid", "shop", packet["availability"]) is None
    for changes in (
        dict(agent_id="other"),
        dict(task_id="other"),
        dict(state="published"),
        dict(borrow_id="other"),
        dict(report={"outcome": "success"}),
        dict(pending_observation=True),
        dict(slice_request=dict(query="other")),
        dict(slice=dict(packet, artifacts=[1])),
        dict(slice=dict(packet, availability=dict(packet["availability"], error_code="rate_limit"))),
        dict(envelope=dict(task["envelope"], task_id="guest")),
        dict(envelope=dict(task["envelope"], eligible_versions={})),
        dict(envelope=dict(task["envelope"], protocol="guest")),
        dict(situation=dict(task["situation"], constraints=["required"])),
    ):
        assert _live(dict(task, **changes), packet) is None
    for fields in (dict(versions={"x": 1}), dict(hashes={"x": "h"}), dict(weights={"x": 1}), dict(contracts={"x": 1}), dict(source_sections={"x": 1})):
        with monkeypatch.context() as edit:
            edit.setitem(req, "refresh_snapshot", dict(req["refresh_snapshot"], **fields))
            assert _live(task, packet) is None
    for k, v in (("catalog_snapshot", {}), ("query_enabled", True), ("query", "other"), ("eligible_versions", None), ("agent_id", "unknown")):
        with monkeypatch.context() as edit:
            edit.setitem(req, k, v)
            assert _live(task, packet) is None


@pytest.mark.parametrize(
    "restriction",
    [
        dict(constraints=["must"]),
        dict(facts={"source.app.id": "billing"}),
        dict(source_conflicts={"approved": 1}),
        dict(goal="use"),
        dict(relation="agent"),
        dict(coverage=["must"]),
        dict(capabilities=["other"]),
    ],
)
def test_owner_limits_are_never_replaced_by_a_catalogue(monkeypatch, restriction):
    task, req, packet, _ = _recipient(monkeypatch)
    situation = dict(task["situation"], **restriction)
    task["envelope"]["situation"] = task["situation"] = req["situation"] = situation
    assert _live(task, packet) is None


def test_separate_verified_catalogues_only(monkeypatch):
    task, req, packet, store = _recipient(monkeypatch)
    donor, receipt, events = lab._catalog_proof(3)
    billing, posts, notes = lab._extract(donor, receipt, events)
    scope = _live(task, packet)
    assert gate.source_matches(billing, scope)
    assert gate.source_matches(posts, scope)
    assert not gate.source_matches(notes, scope)
    assert not gate.source_matches({}, scope)
    assert not gate.source_matches(billing, dict(scope, sources=scope["sources"][1:]))
    assert not gate.source_matches(billing, dict(scope, conflicts={"approved": 1}))
    assert not gate.source_matches(billing, dict(scope, facts={"source.app.id": "billing"}))
    assert not gate.source_matches(billing, dict(sources=scope["sources"], facts={}))
    for key in ("catalog_app", "catalog_operation", "note", "body_sha256", "source_task_id", "author_id"):
        assert not gate.source_matches({k: v for k, v in billing.items() if k != key}, scope)
    card = lab._card()
    card["body"] = donor["report"]["experience_candidates"][0]
    meta = json.loads(card["beacon_json"])
    meta["pre"] = [dict(fact="source.app.id", op="eq", value="billing")]
    card["beacon_json"] = json.dumps(meta)
    req["catalog_snapshot"][card["id"]] = [card["version"], practice.content_hash(card)]
    assert gate.applicable(card, scope, billing)
    assert not gate.applicable(card, scope, posts)
    assert not gate.applicable(card, scope, notes)
    assert not gate.applicable(card, scope)
    assert not gate.applicable(dict(card, version=2), scope, billing)
    assert not gate.applicable(dict(card, class_key="another"), scope, billing)
    assert not gate.applicable(dict(card, env="other"), scope, billing)
    assert not gate.applicable(dict(card, retired=True), scope, billing)
    assert not gate.applicable(dict(card, body="other"), scope, billing)
    store.graph_links = lambda: [dict(src=card["id"], dst="other", rel="conflicts")]
    assert not gate.applicable(card, _live(task, packet), billing)
    meta["pre"].append(dict(fact="permission", op="eq", value=True))
    card["beacon_json"] = json.dumps(meta)
    req["catalog_snapshot"][card["id"]] = [card["version"], practice.content_hash(card)]
    assert not gate.applicable(card, scope, billing)
