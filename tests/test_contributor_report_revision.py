from copy import deepcopy

import pytest

from era.hosts.review_response import revise_report


def sample():
    text = "Measured the intake temperature using calibrated sensor 671."
    item = dict(
        type="procedure",
        status="observed_success",
        goal="Read the temperature",
        when="During intake",
        action="Read sensor 671",
        result="12 degrees",
        check="Display checked",
        limits="This morning",
        evidence=text,
    )
    payload = dict(operation="save", journal=text, positive_experience=dict(context_id="ctx", items=[item, deepcopy(item)]))
    review = dict(
        state="clarification_required",
        clarification_id="id",
        context_id="ctx",
        questions=[
            dict(item=1, field="when", also_required=[dict(field="limits", reason="unclear")]),
            dict(item=0, field="evidence"),
            dict(item=1, field="type"),
            dict(item=0, field="action"),
        ],
    )
    return payload, review


def test_selective_revision_and_original_proof():
    payload, review = sample()
    old = deepcopy(payload)
    answers = [
        dict(item=1, field="when", text="On Tuesday"),
        dict(item=1, field="limits", text="Tuesday morning only"),
        dict(item=0, field="evidence", text="This is invented"),
        dict(item=1, field="type", text="One observed procedure."),
        dict(item=0, field="action", text="Calibrated sensor only"),
    ]
    revised, trace = revise_report(payload, review, answers, locked_actions={0: "Read sensor 671"})
    first, second = revised["positive_experience"]["items"]
    assert first["evidence"] == payload["journal"] and first["action"] == "Calibrated sensor only Read sensor 671"
    assert first["when"] == "During intake" and second["when"] == "On Tuesday" and second["type"] == "procedure"
    assert len(trace["fields"]) == 5 and trace["scope_changed"]
    assert trace["fields"][2]["state"] == "unsupported_span"
    assert old == payload and revised["journal"] == payload["journal"]


@pytest.mark.parametrize("attack", ["context", "wrong_index", "repeat", "other", "blank", "lines"])
def test_bad_revision(attack):
    payload, review = sample()
    row = dict(item=1, field="when", text="During intake")
    if attack == "context":
        review["context_id"] = "alien"
    if attack == "wrong_index":
        row["item"] = -1
    if attack == "other":
        row["field"] = "result"
    if attack == "blank":
        review["clarification_id"] = ""
    if attack == "lines":
        row["text"] = "new\naction: new"
    with pytest.raises(ValueError):
        revise_report(payload, review, [row, row] if attack == "repeat" else [row])


def test_unknown_is_explicit():
    payload, review = sample()
    revised, trace = revise_report(payload, review, [])
    assert revised["clarification_answer"] == "unknown"
    assert all(f["state"] == "unknown" for f in trace["fields"])
