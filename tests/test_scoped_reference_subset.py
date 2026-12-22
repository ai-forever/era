"""Two displaced readings can request a public reference on unchanged shared spans only."""

from copy import deepcopy

import pytest

from era.core.instruction_review import agree
from era.core.scoped_catalog import prove
from era.core.situation_schema import SituationEncodingError
from tests.test_reference_scope_review import SCOPE, fixture


def setup(extra="grouped by team", prefix="", second=False, channel=False):
    f, a, b, vote = fixture(f"{prefix}Gather records in SkyDesk {extra}. Compile the results in LogBook.")
    fid = f.items[0]["fragment_id"]
    for row in (a, b):
        row["subquestions"][1]["fragment_id"] = fid
        if channel:
            row["constraint_evidence"][0].update(channel="SkyDesk", mode="required", action_fragment_id=fid)

    def additional(item, text, ref):
        item["constraints"].append(text)
        item["constraint_evidence"].append(dict(constraint=text, fragment_id=ref))
        item["subquestions"][0]["constraints"].append(text)

    additional(b, extra, fid)
    if second:
        additional(b, "records", fid)
    b["constraint_evidence"].reverse()
    return f, a, b, vote


def evaluate(f, a, b, vote, **kw):
    before = deepcopy([a, b])
    with pytest.raises(SituationEncodingError) as failed:
        agree(f, {"constraints": []}, a, b)
    assert str(failed.value) == "ungrounded_subquestion_constraint"
    proof = prove(f, SCOPE, kw, a, b, failed.value, vote)
    assert not failed.value.catalog_evidence and [a, b] == before
    return proof


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("channel", [False, True])
@pytest.mark.parametrize("mode", ["ok", "disagree", "foreign", "added", "abstain"])
def test_subset(reverse, channel, mode):
    f, a, b, answer = setup(channel=channel)
    if reverse:
        a, b = b, a
    roles = []

    def vote(role, request):
        roles.append(role)
        assert request == {"fragments": f.items}
        item = deepcopy(answer)
        if mode == "disagree" and role == "verifier":
            item["targets"].reverse()
        if mode == "foreign":
            item["targets"][0]["name"] = "External"
        if mode == "added":
            item["targets"][0]["name"] = "team"
        if mode == "abstain":
            item.update(decision="abstain", targets=[])
        return item

    found = evaluate(f, a, b, vote)
    assert roles == ["fa", "verifier"]
    if mode == "ok":
        assert found["apps"] == ["logbook", "skydesk"]
        assert found["task_sha256"] == f.task_sha256
    else:
        assert found is None


@pytest.mark.parametrize(
    "change", ["upper", "number", "long", "single", "veto", "owner", "source", "two", "one_valid", "overlap", "changed", "mode", "missing", "other"]
)
def test_no_subset_when_the_required_context_is_not_shared(change):
    extra = {"upper": "Group by team", "number": "group by 3", "long": "group by team after the last update on weekends", "single": "today"}.get(
        change, "grouped by team"
    )
    f, a, b, answer = setup(extra, prefix="Never " if change == "veto" else "", second=change == "two", channel=change == "mode")
    fid = f.items[0]["fragment_id"]
    opts = {}
    if change == "one_valid":
        b["subquestions"][1]["fragment_id"] = f.items[1]["fragment_id"]
    if change == "owner":
        opts["constraints"] = ["local"]
    if change == "source":
        opts["facts"] = {"source.service": True}
    if change == "mode":
        b["constraint_evidence"][-1]["mode"] = "forbidden"
    if change == "changed":
        b["constraint_evidence"][-1]["constraint"] = "in skydesk"
    if change == "missing":
        b["constraint_evidence"][0]["constraint"] = "grouped by"
    if change in {"overlap", "other"}:
        value, ref = ("records in", fid) if change == "overlap" else ("the results", f.items[1]["fragment_id"])
        b["constraint_evidence"][0].update(constraint=value, fragment_id=ref)
        b["constraints"][-1] = value
        b["subquestions"][0]["constraints"][-1] = value
    if change == "missing":
        from era.core.scoped_channel import shared_references

        with pytest.raises(ValueError):
            shared_references(f, a, b)
        return
    assert evaluate(f, a, b, lambda *_: pytest.fail("unexpected vote"), **opts) is None
