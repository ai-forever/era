"""Positive step recall after an incomplete task, using only fake owner records."""

import json
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest

from era.core import worker_report
from era.experience import beacon_relations, borrows, host_steps, memory_reads, practice
from era.foundation import config
from era.foundation.runtime_io import digest
from era.hosts import advice_scope as gate, recall_advice as recall
from era.storage import database as db


def _event(n, kind, body, event_id="local"):
    return dict(seq=n, kind=kind, body=json.dumps(body), digest=digest(body), event_id=event_id)


def _proof():
    donor = dict(task_id="donor", agent_id="fa", borrow_id="first", envelope=dict(text="Collect and compare invoices"))
    row = dict(step=4, operation="GET /billing/invoices", status=200, nonempty=True, shape="list")
    capture = donor[host_steps.EVENT] = host_steps.summarize(donor, [row])
    binding = worker_report.context_id("project", "session", "donor", "fa")
    quote = "Step 4: apis.billing.list_invoices returned data."
    item = dict(
        type="procedure",
        status="observed_success",
        goal="Inspect current invoices",
        when="During preparation",
        action="Step 4: apis.billing.list_invoices",
        result="Unproven worker claim",
        check="Read the response",
        limits="Only this account",
        evidence=quote,
    )
    raw = dict(context_id=binding, items=[item])
    journal = quote + " Final comparison failed."
    bodies = worker_report.proposals(raw, binding, journal)
    draft = dict(outcome="failure", journal=journal, result="Incomplete", positive_experience=raw)
    report = donor["report"] = dict(outcome="failure", journal=journal, result="Incomplete", experience_candidates=bodies)
    review = dict(
        state="ready", context_id=binding, report_sha256=digest(draft), experience_sha256=digest(raw), round=1, questions=[], decision_sha256=digest("FA")
    )
    review["review_sha256"] = digest(review)
    event = dict(
        scope=digest(["net-report:op", binding, "first", capture]),
        event="net-report:op",
        draft=draft,
        review=review,
        approved=digest(["failure", journal, "Incomplete", bodies]),
    )
    events = [_event(2, "host_observation", capture), _event(4, "experience_review", event), _event(6, "task_result", report, "net-report:op")]
    ref = dict(id="approved", version=1)
    receipt = dict(
        state="completed",
        report_accepted=True,
        admitted=[ref],
        candidates=[dict(ref, decision="accepted", index=0, input_positions=[0], candidate_sha256=digest(bodies[0]))],
    )
    return donor, receipt, events


def _extract(donor, receipt, events):
    return gate.verified_steps(donor, receipt, "session", "project", "op", events)


def _catalog_proof(count=1):
    from era.experience import catalog_experience

    donor, receipt, _ = _proof()
    row = dict(
        step=2, operation="GET /api_docs/api_descriptions", status=200, nonempty=True, shape="list", catalog="billing.list_invoices,billing.show_invoices"
    )
    rows = [
        dict(row, step=i + 2, catalog=row["catalog"].replace("billing", app))
        for i, app in enumerate(("billing", "posts", "notes", "shop", "sales", "news")[:count])
    ]
    capture = donor[host_steps.EVENT] = host_steps.summarize(donor, rows)
    binding = worker_report.context_id("project", "session", "donor", "fa")
    empty = dict(context_id=binding, items=[])
    draft = dict(outcome="failure", journal="Worker declined to offer a lesson.", result="Incomplete", positive_experience=empty)
    review = dict(context_id=binding, state="declined", round=2, report_sha256=digest(draft), experience_sha256=digest(empty), questions=[])
    review["review_sha256"] = digest(review)
    items = catalog_experience.items(donor)
    assert items
    proposal = dict(context_id=binding, items=items)
    observations = [item["evidence"] for item in items]
    separate = dict(draft, journal="\n".join(observations), positive_experience=proposal)
    check = dict(
        context_id=binding,
        state="ready",
        round=1,
        report_sha256=digest(separate),
        experience_sha256=digest(proposal),
        questions=[],
        decision_sha256=digest("catalog FA"),
    )
    check["review_sha256"] = digest(check)
    catalog = dict(context_id=binding, capture_sha256=digest(capture), review=check, items=items)
    bodies = worker_report.proposals(proposal, binding, "", observations=observations)
    receipt["candidates"][0]["candidate_sha256"] = digest(bodies[0])
    for pos, body in enumerate(bodies[1:], 1):
        ref = dict(id=f"approved-{pos}", version=1)
        receipt["admitted"].append(ref)
        receipt["candidates"].append(dict(ref, decision="accepted", index=pos, input_positions=[pos], candidate_sha256=digest(body)))
    report = donor["report"] = dict(outcome="failure", journal=draft["journal"], result=draft["result"], experience_candidates=bodies)
    event = dict(
        scope=digest(["net-report:op", binding, "first", capture]),
        event="net-report:op",
        draft=draft,
        review=review,
        catalog=catalog,
        approved=digest(["failure", draft["journal"], draft["result"], bodies]),
    )
    events = [_event(2, "host_observation", capture), _event(4, "experience_review", event), _event(6, "task_result", report, "net-report:op")]
    return donor, receipt, events


def test_catalog_is_a_separately_reviewed_nonexecutable_observation():
    donor, receipt, events = _catalog_proof()
    src = deepcopy(donor)
    (ref,) = _extract(donor, receipt, events)
    assert donor == src
    candidate = donor["report"]["experience_candidates"][0]
    assert "Evidence tool SHA256:" in candidate
    card = dict(_card(), body=candidate)
    notice = recall.observation(ref, card)
    item = json.loads(events[1]["body"])["catalog"]["items"][0]
    assert not notice["executable"] and notice["body"] == item["result"] + " " + item["limits"]
    assert "Evidence tool" not in recall.observation(dict(id=ref["id"], version=1), card)["body"]
    assert "Worker declined" not in notice["body"] and "Evidence tool" not in notice["body"]


@pytest.mark.parametrize(
    "change",
    ["no_proof", "unbound", "wrong_hash", "changed_item", "missing_review", "held", "missing_decision", "unrelated_review", "not_declined", "changed_position"],
)
def test_reject_broken_catalog_proofs(change):
    donor, receipt, events = _catalog_proof()
    event = json.loads(events[1]["body"])
    cat = event["catalog"]
    if change == "no_proof":
        event.pop("catalog")
    if change == "unbound":
        cat["context_id"] = digest("unrelated")
    if change == "wrong_hash":
        cat["capture_sha256"] = digest("not the signed step")
    if change == "changed_item":
        cat["items"][0]["result"] = "An unobserved action"
    if change == "missing_review":
        cat.pop("review")
    if change == "held":
        cat["review"]["state"] = "clarification_required"
    if change == "missing_decision":
        cat["review"].pop("decision_sha256")
    if change == "unrelated_review":
        cat["review"]["report_sha256"] = event["review"]["report_sha256"]
    if change == "not_declined":
        event["review"]["state"] = "ready"
    if change == "changed_position":
        receipt["candidates"][0]["candidate_sha256"] = digest("unrelated")
    for r in [event["review"], cat.get("review")]:
        if r:
            r["review_sha256"] = digest({k: v for k, v in r.items() if k != "review_sha256"})
    events[1] = _event(4, "experience_review", event)
    assert not _extract(donor, receipt, events)


def _card():
    body = _proof()[0]["report"]["experience_candidates"][0]
    meta = dict(
        schema="beacon-v1",
        address=dict(goal="inspect", relation="reader", constraints=[]),
        dependencies=[],
        pre=[],
        post=[dict(id="seen", fact="data", op="eq", value=True)],
    )
    return dict(
        id="approved",
        version=1,
        source_task_id="donor",
        author_id="fa",
        title="Read",
        body=body,
        beacon_json=json.dumps(meta),
        preconditions="",
        retired=False,
        env="shop",
        class_key="billing",
        kind="skill",
        status=config.ST_VERIFIED,
    )


def _request(card):
    snapshot = dict(versions={card["id"]: card["version"]}, hashes={card["id"]: practice.content_hash(card)})
    return dict(task_id="reader", agent_id="agent", class_key="billing", eligible_versions=None, refresh_snapshot=snapshot)


def test_one_signed_get_does_not_authorize_the_claim():
    donor, receipt, events = _proof()
    (ref,) = _extract(donor, receipt, events)
    card = _card()
    notice = recall.observation(ref, card)
    assert notice["executable"] is False and notice["mode"] == "advice_only"
    assert "HTTP 200" in notice["body"] and "billing" in notice["body"]
    assert all(t not in notice["body"] for t in ("list_invoices", "Unproven", "journal", "Incomplete", "account"))
    for change in (
        dict(source_task_id="elsewhere"),
        dict(author_id="another"),
        dict(retired=True),
        dict(version=2),
        dict(status=config.ST_MINORITY),
        dict(warning="conflict"),
        dict(body="new body"),
    ):
        assert recall.observation(ref, dict(card, **change)) is None


@pytest.mark.parametrize(
    "change",
    [
        "no_proof",
        "late_proof",
        "wrong_agent",
        "missing_review",
        "altered_host_digest",
        "wrong_approval",
        "stale_report",
        "worker_claim",
        "wrong_task",
        "wrong_version",
        "no_receipt",
        "index",
        "position",
        "hash",
        "held",
        "unknown",
        "negative",
    ],
)
def test_failed_task_fails_closed(change):
    d, r, events = _proof()
    candidate = r["candidates"][0]
    if change == "no_proof":
        events.pop(0)
    if change == "late_proof":
        events[0]["seq"] = 5
    if change == "wrong_agent":
        d["agent_id"] = "another"
    if change == "missing_review":
        events.pop(1)
    if change == "altered_host_digest":
        events[0]["digest"] = digest("unrelated")
    if change == "wrong_approval":
        event = json.loads(events[1]["body"])
        event["approved"] = digest("something else")
        events[1] = _event(4, "experience_review", event)
    if change == "stale_report":
        d["report"]["journal"] += " more"
    if change == "worker_claim":
        events[0]["kind"] = "worker_claim"
    if change == "wrong_task":
        d["task_id"] = "not_donor"
    if change == "wrong_version":
        candidate["version"] = 2
    if change == "no_receipt":
        r["admitted"] = []
    if change == "index":
        candidate["index"] = True
    if change == "position":
        candidate["input_positions"] = [1]
    if change == "hash":
        candidate["candidate_sha256"] = digest("forgery")
    if change == "held":
        r["state"] = "held"
    if change == "unknown":
        d["report"]["outcome"] = "unknown"
    if change == "negative":
        candidate["decision"] = "minority"
    assert _extract(d, r, events) == []


@pytest.mark.parametrize(
    "bad",
    [
        dict(step=3),
        dict(count=2),
        dict(status=400),
        dict(status=500),
        dict(status=202),
        dict(nonempty=False),
        dict(shape="none"),
        dict(operation="GET /other/invoices"),
        dict(operation="POST /billing/invoices"),
    ],
)
def test_named_read_needs_the_actual_host_operation(bad):
    d, _, _ = _proof()
    row = d[host_steps.EVENT]["rows"][0]
    x = {"action": "Step 4: apis.billing.list_invoices", "evidence": "Step 4: billing.list_invoices"}
    assert gate.step_note(x, [dict(row, **bad)]) is None


def test_exact_route_disambiguates_only_one_call():
    d, _, _ = _proof()
    row = d[host_steps.EVENT]["rows"][0]
    other = dict(row, operation="GET /billing/expenses")
    read = "Step 4: apis.billing.list_invoices"
    route = "Step 4: GET /billing/invoices"
    assert gate.step_note(dict(action=read + ".", evidence="I read billing in Step 4."), [row])
    assert not gate.step_note(dict(action=read + ".", evidence="Step 4: apis.billing.list_expenses."), [row])
    assert not gate.step_note(dict(action="Step 4.1: billing", evidence=read), [row])
    assert not gate.step_note(dict(action="Step 4: get /billing/expenses", evidence=read), [row])
    assert gate.step_note(dict(action=read, evidence=read), [row, other]) is None
    assert gate.step_note(dict(action=route, evidence=route), [row, other])
    assert gate.step_note(dict(action=route, evidence=route), [row, dict(row, status=400)]) is None
    for text in ("Step 4: GET /billing/invoices/{n}", read, "Step 4: GET /billing/expenses", "Step 3: GET /billing/invoices"):
        assert not gate.step_note(dict(action=text, evidence=route), [row])
    for text in ("No citation", "Step 3 billing", "Step 4 other", "Step 4 apis.billing.list_expenses", "Step 4 billing and Step 6"):
        assert not gate.step_note(dict(action=read, evidence=text), [row])


@pytest.mark.parametrize("case", ["constraint", "env", "class", "dependency", "precondition", "conflict", "stale", "changed_hash", "kind"])
def test_current_scope_blocks_unsafe_reuse(case):
    card = _card()
    scope = dict(env="shop", request=_request(card), denied=set(), facts={}, constraints=[], entries={})
    assert gate.applicable(card, scope)
    if case == "env":
        scope["env"] = "warehouse"
    if case == "class":
        scope["request"]["class_key"] = "other"
    if case == "kind":
        scope["request"]["kinds"] = ["tool"]
    if case == "conflict":
        scope["denied"].add("approved")
    if case == "changed_hash":
        card["body"] = "replacement"
    if case == "stale":
        scope["request"]["refresh_snapshot"]["versions"]["approved"] = 2
    if case in ("constraint", "dependency", "precondition"):
        meta = json.loads(card["beacon_json"])
        if case == "dependency":
            meta["dependencies"] = [dict(artifact_id="missing", version=1)]
        if case == "constraint":
            meta["address"]["constraints"] = ["private"]
        if case == "precondition":
            meta["pre"] = [dict(fact="allowed", op="eq", value=True)]
        card["beacon_json"] = json.dumps(meta)
        scope["request"] = _request(card)
    assert not gate.applicable(card, scope)


class _Snapshot:
    def __init__(self, body, events):
        self.body = body
        self.events = events

    def execute(self, sql, params):
        if "network_publications" in sql:
            rows = [dict(operation="op", body=json.dumps(self.body), task_key="source")]
        else:
            assert params == ("session", "source")
            rows = self.events
        return SimpleNamespace(fetchall=lambda: rows)


def test_catalogue_replay_respects_the_explicit_owner_profile():
    with worker_report.unbounded():
        donor, receipt, events = _catalog_proof(6)
    snapshot = _Snapshot(donor, events)
    owner = SimpleNamespace(binding=dict(session_id="session", project_id="project"))
    network = SimpleNamespace(
        sid="session", db=SimpleNamespace(receipt_snapshot=lambda: nullcontext(snapshot)), owner=owner, _stored_receipt=lambda snap, op: receipt
    )

    def get():
        return recall._references(network, "reader", donor["envelope"])

    assert get() == []
    owner.config = dict(unbounded_lessons=False)
    assert get() == []
    owner.config = dict(unbounded_lessons=True)
    assert [r["id"] for r in get()] == [r["id"] for r in receipt["admitted"]]
    assert worker_report.lesson_limit() == worker_report.MAX_LESSONS
    owner.config = {}
    assert get() == []


def test_replay_rechecks_both_sides_without_mutating_the_pinned_advice(monkeypatch):
    donor, receipt, records = _proof()
    snapshot = _Snapshot(donor, records)
    pins = []
    conn = SimpleNamespace(
        receipt_snapshot=lambda: nullcontext(snapshot),
        execute=lambda sql, params: SimpleNamespace(fetchone=lambda: (json.dumps(pins[0]), digest(pins[0])) if pins else None),
    )
    journal = SimpleNamespace(append=lambda *args: pins.append(deepcopy(args[-1])))
    network = SimpleNamespace(
        db=conn,
        namespace="market",
        sid="session",
        _stored_receipt=lambda snap, op: receipt,
        owner=SimpleNamespace(binding=dict(project_id="project", session_id="session"), service=SimpleNamespace(journal=journal)),
    )
    task = dict(task_id="reader", agent_id="agent", borrow_id="lease", situation={}, envelope=deepcopy(donor["envelope"]))
    lease = dict(closed_at=None, expires_at=1e12, agent_id="agent", env="shop")
    card = _card()
    request = _request(card)
    links = []
    blocks = {}
    store = SimpleNamespace(graph_artifacts=lambda: {"approved": card}, graph_links=lambda: links, section_ids=set, address_head=lambda: "")
    monkeypatch.setattr(db, "document_read", nullcontext)
    monkeypatch.setattr(db, "network_owner_records", lambda: SimpleNamespace(active_lease=lambda b: lease))
    monkeypatch.setattr(db, "memory_rows", lambda: store)
    monkeypatch.setattr(borrows, "delivery_receipt", lambda bid: {"request": request, "payload": {}})
    monkeypatch.setattr(beacon_relations, "restrictions", lambda a, f: (blocks, [], []))
    monkeypatch.setattr(memory_reads, "revalidate_material", lambda aid, env, now, facts: card)
    delivery = dict(artifacts=[], borrow_id="lease")

    def fetch():
        return recall.recall(network, "reader", task, delivery, 4096, None)

    notices = fetch()
    assert len(notices) == 1 and fetch() == notices and len(pins) == 1
    assert set(pins[0]["refs"][0]) == {"id", "version", "content_sha256"}
    blocks["approved"] = ["scoped"]
    assert fetch() == []
    blocks.clear()
    links.append(dict(src="approved", dst="other", rel="conflicts"))
    assert fetch() == []
    links.clear()
    task["situation"]["source_conflicts"] = {"approved": 1}
    assert fetch() == []
    task["situation"].clear()
    task["situation"]["subquestions"] = [dict(goal="vendor", relation="list", constraints=["private"], source_quote="restricted")]
    assert fetch() == []
    task["situation"].clear()
    request["eligible_versions"] = {}
    assert fetch() == []
    request["eligible_versions"] = None
    assert fetch() == notices
    donor["envelope"]["text"] = "different"
    assert fetch() == []
    donor["envelope"] = deepcopy(task["envelope"])
    records.pop(0)
    assert fetch() == [] and len(pins) == 1
