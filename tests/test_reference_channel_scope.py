"""Only narrow a mandatory service boundary for public references, never for execution."""

from copy import deepcopy

import pytest

from era.core.instruction_review import agree
from era.core.scoped_catalog import prove
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError
from era.foundation.runtime_io import digest

SCOPE = digest(["session", "proof", "trial"])


def inputs(extra=" boards", prefix=""):
    f = TaskFragments(f"{prefix}Gather the tasks in SkyDesk{extra}. Cross-check the metrics in LogBook.", SCOPE)
    a, b = [v["fragment_id"] for v in f.items]
    x = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=a,
        goal="gather the tasks",
        relation="agent for requester",
        constraints=["SkyDesk", "in LogBook"],
        constraint_evidence=[
            dict(constraint="SkyDesk", channel="SkyDesk", mode="required", fragment_id=a, action_fragment_id=a),
            dict(constraint="in LogBook", fragment_id=b),
        ],
        subquestions=[
            dict(goal="gather", relation="agent for requester", fragment_id=a, constraints=["SkyDesk"]),
            dict(goal="check", relation="agent for requester", fragment_id=b, constraints=["in LogBook"]),
        ],
        requested_sources=[],
        coverage=[],
        unresolved_discriminators=[],
    )
    y = deepcopy(x)
    change(y, "SkyDesk" + extra)
    y["subquestions"][1]["fragment_id"] = a
    target = dict(decision="public_catalogs", targets=[dict(name="SkyDesk", fragment_id=a), dict(name="LogBook", fragment_id=b)])
    return f, x, y, target


def change(reading, text):
    reading["constraints"][0] = text
    reading["constraint_evidence"][0]["constraint"] = text
    reading["subquestions"][0]["constraints"] = [text]


def evaluate(f, x, y, review):
    with pytest.raises(SituationEncodingError) as failed:
        agree(f, {}, x, y)
    assert str(failed.value) == "ungrounded_subquestion_constraint"
    return prove(f, SCOPE, {}, x, y, failed.value, review)


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("vote", ["both", "different", "declined", "other pair", "extra app"])
def test_scoped_channel(reverse, vote):
    f, x, y, proposed = inputs()
    calls = []

    def assess(role, request):
        assert request == {"fragments": f.items}
        calls.append(role)
        choice = deepcopy(proposed)
        if (vote == "different" and role == "verifier") or vote == "declined":
            return {"decision": "abstain", "targets": []}
        if vote == "other pair":
            choice["targets"][0]["name"] = "boards"
        if vote == "extra app":
            choice["targets"].append(choice["targets"][-1])
        return choice

    before = digest([x, y])
    result = evaluate(f, y, x, assess) if reverse else evaluate(f, x, y, assess)
    assert calls == ["fa", "verifier"]
    assert before == digest([x, y])
    if vote == "both":
        assert result and result["apps"] == ["logbook", "skydesk"] and result["task_sha256"] == f.task_sha256
    else:
        assert result is None


def forbidden(*args):
    pytest.fail("the readings must be rejected before secondary review")


@pytest.mark.parametrize("extra", [" public boards", "  boards", " Archive2", " café", " и", " support_team", " A-B", " or", " " + "X" * 41])
def test_bad_suffix(extra):
    f, x, y, _ = inputs(extra)
    assert evaluate(f, x, y, forbidden) is None


@pytest.mark.parametrize("mutation", ["other_action", "no_action", "both_elsewhere", "case", "untagged", "forbidden", "ordinal", "duplicate", "two", "other"])
def test_disallowed_channel(mutation):
    f, x, y, _ = inputs(prefix="SkyDesk records " if mutation == "duplicate" else "")
    row = y["constraint_evidence"][0]
    b = f.items[1]["fragment_id"]
    if mutation == "other_action":
        row["action_fragment_id"] = b
    elif mutation == "no_action":
        del row["action_fragment_id"]
    elif mutation == "both_elsewhere":
        row["action_fragment_id"] = x["constraint_evidence"][0]["action_fragment_id"] = b
    elif mutation == "case":
        row["channel"] = "skydesk"
    elif mutation == "untagged":
        for key in ("channel", "mode", "action_fragment_id"):
            del row[key]
    elif mutation == "forbidden":
        row["mode"] = "forbidden"
    elif mutation == "ordinal":
        row["fragment_id"] += "@1"
    elif mutation == "two":
        y["constraints"][1] = y["constraint_evidence"][1]["constraint"] = y["subquestions"][1]["constraints"][0] = "LogBook"
    elif mutation == "other":
        change(y, "SkyDesk boards")
        row["channel"] = "boards"
    assert prove(f, SCOPE, {}, x, y, SituationEncodingError("ungrounded_subquestion_constraint"), forbidden) is None
