"""Replay all nine FA fields independently, after validating the whole owner capture."""

from __future__ import annotations

from copy import deepcopy
import json

import pytest

from era.experience import catalog_experience as ce, experience_intake as intake, host_steps
from era.foundation import worker_frame
from era.foundation.runtime_io import digest
from tests import test_public_reference_groups as batch
from tests import test_partial_task_recall as history


def _answer(blocked):
    rows = []
    for pos in range(4):
        fields = {k: {"reason": "ok", "question": ""} for k in intake.FIELDS}
        if pos in blocked:
            fields["goal"] = {"reason": blocked[pos], "question": " What does this lookup establish? "}
        rows.append(dict(item=pos, **fields))
    return dict(items=rows)


def _prepare(monkeypatch, blocked, *, owner=True):
    task = dict(batch.BINDING, envelope={"text": "Inspect the public Store catalogue."})
    steps = batch._batch(("library", "store", "stock", "news"))
    steps.append(dict(step=2, operation="GET /store/items", shape="dict", status=200, nonempty=True, read_method="store.list_items"))
    capture = task[host_steps.EVENT] = host_steps.summarize(task, steps)
    binding = digest("one external worker")
    original = dict(outcome="failure", result="Incomplete", journal="Worker declined.", positive_experience=dict(context_id=binding, items=[]))
    items = ce.items(task)
    draft = ce.draft(original, items)
    answers = []

    def respond(role, tier, system, prompt, **kwargs):
        assert role == "fa" and system.startswith("ERA_EXPERIENCE_INTAKE_V1")
        payload = json.loads(prompt)
        assert payload["positive_experience"] == draft["positive_experience"]
        assert payload["host_steps"] == host_steps.for_review(task)
        assert payload["required_issues"] == [{}, {}, {}, {}]
        assert ("evidence_origin" in payload) is owner
        answers.append(_answer(blocked))
        return answers[-1]

    monkeypatch.setattr(intake.llm, "ask_role_json", respond)
    frame = dict(context_id=binding, task_id=task["task_id"], fa_agent_id=task["agent_id"], borrow_id=task["borrow_id"], host_steps=host_steps.for_review(task))
    with worker_frame.bind(frame):
        review = intake.review(task, **draft, evidence_origin="signed_host_catalog" if owner else None)
    assert len(answers) == 1
    assert review["decision_sha256"] == digest(_answer(blocked))
    assert review["review_sha256"] == digest({k: v for k, v in review.items() if k != "review_sha256"})
    return task, original, dict(context_id=binding, capture_sha256=digest(capture), review=review, items=items)


def _seal(review):
    review["review_sha256"] = digest({k: v for k, v in review.items() if k != "review_sha256"})


def test_verified_steps_binds_compact_index_to_original_middle_row():
    donor, receipt, events = history._catalog_proof(4)
    event = json.loads(events[1]["body"])
    catalog = event["catalog"]
    blocked = {0: "negative", 2: "unclear", 3: "unsupported"}
    answer = _answer(blocked)
    review = catalog["review"]
    review.update(
        catalog_decision_v2=answer,
        decision_sha256=digest(answer),
        report_sha256=digest({"domain": "signed_host_catalog_v2", "report": ce.draft(event["draft"], catalog["items"])}),
        state="rejected",
        questions=[dict(item=i, field="goal", reason=reason, question="What does this lookup establish?") for i, reason in blocked.items()],
    )
    _seal(review)
    report = donor["report"]
    report["experience_candidates"] = [report["experience_candidates"][1]]
    event["approved"] = digest([report[k] for k in ("outcome", "journal", "result", "experience_candidates")])
    events[1] = history._event(4, "experience_review", event)
    events[2] = history._event(6, "task_result", report, "net-report:op")
    rejected = receipt["candidates"][0]
    middle = dict(receipt["candidates"][1], index=0, input_positions=[0])
    receipt.update(candidates=[middle], admitted=[receipt["admitted"][1]])
    (result,) = history._extract(donor, receipt, events)
    target = catalog["items"][1]
    assert result["note"] == target["result"] + " " + target["limits"]
    assert result["id"] == middle["id"] and result["catalog_app"] == "posts"
    for edit in (dict(index=1), dict(input_positions=[1]), dict(candidate_sha256=rejected["candidate_sha256"])):
        assert not history._extract(donor, dict(receipt, candidates=[dict(middle, **edit)]), events)


@pytest.mark.parametrize(
    ("blocked", "state", "indices"),
    [
        ({}, "ready", [0, 1, 2, 3]),
        ({1: "unclear", 2: "unclear", 3: "unclear"}, "clarification_required", [0]),
        ({0: "unclear", 2: "unsupported", 3: "missing"}, "clarification_required", [1]),
        ({0: "negative", 2: "inconsistent"}, "rejected", [1, 3]),
        ({i: "negative" for i in range(4)}, "rejected", []),
        ({i: "unclear" for i in range(4)}, "clarification_required", []),
    ],
)
def test_complete_fa_review_projected_in_original_order(monkeypatch, blocked, state, indices):
    task, original, record = _prepare(monkeypatch, blocked)
    before = deepcopy((task, original, record))
    review = record["review"]
    assert review["state"] == state
    assert review["catalog_decision_v2"] == _answer(blocked)
    assert review["report_sha256"] == digest({"domain": "signed_host_catalog_v2", "report": ce.draft(original, record["items"])})
    assert [q["item"] for q in review["questions"]] == sorted(blocked)
    assert all(q["question"] == "What does this lookup establish?" for q in review["questions"])
    chosen, bodies = ce.approved_selection(task, original, record)
    assert chosen == [record["items"][i] for i in indices]
    assert len(bodies) == len(indices)
    assert bodies == ce.approved(task, original, record)
    for row, body in zip(chosen, bodies, strict=True):
        assert row["result"] in body and "Evidence tool SHA256:" in body
        assert not any(record["items"][i]["goal"] in body for i in blocked)
    assert before == (task, original, record)


@pytest.mark.parametrize("blocked", [{}, {1: "unclear"}])
def test_worker_and_committed_v1_remain_batch_scoped(monkeypatch, blocked):
    task, original, record = _prepare(monkeypatch, blocked, owner=False)
    review = record["review"]
    assert "catalog_decision_v2" not in review
    assert review["report_sha256"] == digest(ce.draft(original, record["items"]))
    assert review["state"] == ("clarification_required" if blocked else "ready")
    # An ordinary Bastion acceptance carries a worker decision for every item.
    # It cannot be replayed as a signed-host catalogue receipt.
    if blocked:
        assert "final_decisions" not in review
        assert ce.approved(task, original, record) == []
    else:
        assert review["final_decisions"] == [dict(item=i, decision="accept", reason="reviewed") for i in range(4)]
        with pytest.raises(ValueError, match="catalog_review_mismatch"):
            ce.approved(task, original, record)

    # Reconstruct the committed v1 format independently of the current worker
    # verdict. The old owner sealed the entire batch, without per-item choices.
    legacy = dict(
        context_id=record["context_id"],
        round=1,
        decision_sha256=digest(_answer(blocked)),
        report_sha256=digest(ce.draft(original, record["items"])),
        experience_sha256=digest(ce.draft(original, record["items"])["positive_experience"]),
        state="clarification_required" if blocked else "ready",
        questions=[dict(item=i, field="goal", reason=reason, question="What does this lookup establish?") for i, reason in blocked.items()],
    )
    _seal(legacy)
    selected, bodies = ce.approved_selection(task, original, dict(record, review=legacy))
    assert selected == ([] if blocked else record["items"])
    assert bodies == ce.approved(task, original, dict(record, review=legacy))
    assert len(bodies) == (0 if blocked else 4)


@pytest.mark.parametrize(
    "change",
    [
        "remove",
        "downgrade",
        "null",
        "digest",
        "false_index",
        "omit_row",
        "duplicate",
        "omitted_field",
        "extra_field",
        "space",
        "missing_question",
        "unknown_reason",
        "malformed_pair",
        "state",
        "questions",
        "bool_question_index",
        "round",
        "extra_positions",
        "reordered_items",
        "missing_sibling",
        "broken_group",
        "worker_item",
        "wrong_report",
        "unexpected_decision_key",
        "version_alias",
    ],
)
def test_edited_or_downgraded_review_fails_closed_even_after_rehash(monkeypatch, change):
    task, original, record = _prepare(monkeypatch, {1: "unclear"})
    review = record["review"]
    answer = review["catalog_decision_v2"]
    rows = answer["items"]
    if change == "remove":
        review.pop("catalog_decision_v2")
    elif change == "downgrade":
        review.pop("catalog_decision_v2")
        review.update(state="ready", questions=[])
    elif change == "null":
        review["catalog_decision_v2"] = None
    elif change == "digest":
        review["decision_sha256"] = digest("different")
    elif change == "false_index":
        rows[0]["item"] = False
    elif change == "omit_row":
        rows.pop()
    elif change == "duplicate":
        rows[2] = rows[3]
    elif change == "omitted_field":
        rows[2].pop("limits")
    elif change == "extra_field":
        rows[2]["extra"] = rows[2]["check"]
    elif change == "space":
        rows[0]["type"]["question"] = " "
    elif change == "missing_question":
        rows[1]["goal"]["question"] = " "
    elif change == "unknown_reason":
        rows[1]["goal"]["reason"] = "maybe"
    elif change == "malformed_pair":
        rows[2]["goal"] = []
    elif change == "state":
        review["state"] = "ready"
    elif change == "questions":
        review["questions"] = []
    elif change == "bool_question_index":
        review["questions"][0]["item"] = True
    elif change == "round":
        review["round"] = True
    elif change == "extra_positions":
        record["positions"] = [0, 1]
    elif change == "reordered_items":
        record["items"].reverse()
    elif change == "missing_sibling":
        record["items"].pop(1)
    elif change == "broken_group":
        task[host_steps.EVENT]["rows"].pop(1)
    elif change == "worker_item":
        original["positive_experience"]["items"] = [record["items"][0]]
    elif change == "wrong_report":
        review["report_sha256"] = digest(ce.draft(original, record["items"]))
    elif change == "unexpected_decision_key":
        answer["accepted"] = [0]
    elif change == "version_alias":
        review["catalog_decision_v1"] = review.pop("catalog_decision_v2")
    if change != "digest":
        review["decision_sha256"] = digest(answer)
    _seal(review)
    with pytest.raises(ValueError):
        ce.approved(task, original, record)
