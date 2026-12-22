"""Worker follow-ups retain every unmet decision, including across replay."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from era.experience import experience_intake as intake
from era.hosts import experience_dialogue as dialogue
from tests.test_interview_constraints import interview as interview, verdict


def _prior(review, args):
    return dict(review, previous_experience=deepcopy(args["positive_experience"]))


def test_same_basis_one_question_all_fields_but_separate_items(request):
    task, args, replies, _ = request.getfixturevalue("interview")
    items = args["positive_experience"]["items"]
    items.append(dict(items[0], action="Read invoice", goal="Verify invoice"))
    del items[0]["check"]
    decision = verdict({"check": "missing", "limits": "unsupported"}, {"check": "unclear"})
    question = "Which week was checked to support this total?"
    decision["items"][0]["check"]["question"] = question
    decision["items"][0]["limits"]["question"] = question.upper().replace("WAS", "  WAS")
    decision["items"][1]["check"]["question"] = question
    replies.append(deepcopy(decision))
    first = intake.review(task, **args)
    assert first["questions"] == [
        dict(item=0, field="check", reason="missing", question=question, also_required=[dict(field="limits", reason="unsupported")]),
        dict(item=1, field="check", reason="unclear", question=question),
    ]
    assert "also_required" in dialogue._result(first, args)[1]["instructions"]
    second = intake.review(task, **args, previous=[_prior(first, args)])
    assert second["questions"] == []
    assert [(g["item"], g["field"]) for g in second["unresolved"]] == [(0, "check"), (0, "limits"), (1, "check")]
    assert "check" not in items[0]


@pytest.mark.parametrize("reason", ["unclear", "negative"])
def test_unchanged_reply_cannot_resample_or_publish(request, reason):
    task, args, replies, calls = request.getfixturevalue("interview")
    replies.extend([verdict({"check": reason}), verdict({})])
    first = intake.review(task, **args)
    history = [_prior(first, args)]
    second = intake.review(task, **args, previous=history)
    assert second["state"] == first["state"] and len(calls) == 1
    assert second["retained_from"] == first["review_sha256"] and second["questions"] == []
    assert second["unresolved"] == [dict(item=0, field="check", reason=reason, asked_round=1)]
    candidates, pending = dialogue._result(second, args)
    assert candidates is None and not pending["publication_dispatched"] and not pending["admitted"]
    assert pending["clarification_id"] == second["review_sha256"] and pending["unresolved"] == second["unresolved"]
    with pytest.raises(ValueError, match="invalid_experience_review"):
        dialogue._result(dict(second, state="ready"), args)
    history.append(_prior(second, args))
    args["journal"] += " Compared both sums against a separate copy."
    done = intake.review(task, **args, previous=history)
    assert done["state"] == "ready" and done["round"] == 3 and calls[-1]["previous"] == history
    history[-1]["unresolved"].clear()
    with pytest.raises(ValueError, match="experience_history_mismatch"):
        intake.review(task, **args, previous=history)


def test_partial_answer_repeated_prompt_withheld_but_new_gap_asked(request):
    task, args, replies, calls = request.getfixturevalue("interview")
    new = verdict({"check": "unclear", "limits": "unsupported"})
    new["items"][0]["check"]["question"] = "CLARIFY   this check ?"
    new["items"][0]["limits"]["question"] = "Which dates define the scope of this total?"
    replies.extend([verdict({"check": "unclear"}), new, verdict({"check": "unclear"}), verdict({})])
    first = intake.review(task, **args)
    history = [_prior(first, args)]
    item = args["positive_experience"]["items"][0]
    item["check"] = "Compared two numbers"
    second = intake.review(task, **args, previous=history)
    assert second["state"] == "clarification_required"
    assert second["questions"] == [dict(item=0, field="limits", **new["items"][0]["limits"])]
    assert second["unresolved"] == [dict(item=0, field="check", reason="unclear", asked_round=1)]
    history.append(_prior(second, args))
    item["limits"] = "Last Monday to Sunday"
    third = intake.review(task, **args, previous=history)
    assert third["questions"] == [] and third["unresolved"] == second["unresolved"]
    history.append(_prior(third, args))
    item["check"] = "Compared weekly sum to a separate ledger"
    done = intake.review(task, **args, previous=history)
    assert done["state"] == "ready" and calls[-1]["previous"] == history and "unresolved" not in done


def test_new_specific_question_on_partly_answered_field(request):
    task, args, replies, _ = request.getfixturevalue("interview")
    amend = verdict({"check": "unclear"})
    followup = "Which independent source validates that sum?"
    amend["items"][0]["check"]["question"] = followup
    replies.extend([verdict({"check": "unclear"}), amend])
    first = intake.review(task, **args)
    history = [_prior(first, args)]
    args["positive_experience"]["items"][0]["check"] = "Confirmed by another sum"
    second = intake.review(task, **args, previous=history)
    assert second["questions"] == [dict(item=0, field="check", reason="unclear", question=followup)]


def test_changing_only_a_sibling_cannot_waive_the_original_gap_after_reorder(request):
    task, args, replies, _ = request.getfixturevalue("interview")
    items = args["positive_experience"]["items"]
    items.append(dict(items[0], goal="Compare balances", action="Read invoice"))
    replies.extend([verdict({"result": "negative"}, {}), verdict({}, {}), verdict({})])
    first = intake.review(task, **args)
    history = [_prior(first, args)]
    items.reverse()
    items[0]["check"] = "Compared both balances"
    second = intake.review(task, **args, previous=history)
    assert second["state"] == "rejected" and second["questions"] == []
    assert second["unresolved"] == [dict(item=1, field="result", reason="negative", asked_round=1)]
    history.append(_prior(second, args))
    items.pop()
    assert intake.review(task, **args, previous=history)["state"] == "ready"


def test_replacing_item_at_same_position_does_not_hide_new_question(request):
    task, args, replies, _ = request.getfixturevalue("interview")
    items = args["positive_experience"]["items"]
    replies.extend([verdict({"check": "unclear"}), verdict({"check": "unclear"})])
    first = intake.review(task, **args)
    history = [_prior(first, args)]
    items[0].update(action="Read bills", goal="Verify balances", result="Bills match")
    second = intake.review(task, **args, previous=history)
    assert second["questions"] == first["questions"] and "unresolved" not in second
    history.append(_prior(second, args))
    items.clear()
    assert intake.review(task, **args, previous=history)["state"] == "declined"


def test_acknowledgement_is_idempotent_and_later_answer_can_resolve(request, monkeypatch):
    task, args, replies, calls = request.getfixturevalue("interview")
    task.update(state="running", slice="live")
    replies.extend([verdict({"check": "unclear"}), verdict({})])
    events = []
    service = SimpleNamespace(_stage=lambda oid, payload, run: run(), _event=lambda oid, sid, key, kind, event: events.append(deepcopy(event)))
    owner = SimpleNamespace(_sid=lambda: "s", _is_active=lambda: True, binding=dict(project_id="p"), service=service)
    monkeypatch.setattr(dialogue, "_events", lambda owner, key, kind: events if kind == "experience_review" else [])
    monkeypatch.setattr(dialogue, "lease_active", lambda task: True)
    monkeypatch.setattr(dialogue, "_run", lambda owner, task, oid, payload, initial: intake.review(task, **payload))

    def submit(turn=None):
        return dialogue.assess(owner, "k", task, "event", **args, experience_candidates=None, clarification_id=turn)

    _, first = submit()
    _, second = submit(first["clarification_id"])
    assert second["round"] == 2 and second["questions"] == [] and second["unresolved"]
    assert submit(first["clarification_id"]) == submit(second["clarification_id"]) == (None, second)
    assert len(events) == 2 and len(calls) == 1 and not any("approved" in event for event in events)
    args["positive_experience"]["items"][0]["check"] = "Compared both independent weekly sums"
    candidates, pending = submit(second["clarification_id"])
    assert pending is None and len(candidates) == 1 and len(calls) == 2
    assert len(events) == 3 and "approved" in events[-1]
    assert calls[-1]["previous"][-1]["unresolved"] == second["unresolved"]
