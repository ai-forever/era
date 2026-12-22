"""Independent address agreement before looking up an artifact or drawing a conclusion."""

from copy import deepcopy
import json
from unittest.mock import Mock, patch

import pytest

from era.core.instruction_review import agree
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError
from era.experience import beacon, memory_situation
from era.foundation.runtime_io import digest
from era.models.codex_schema import check_local

TEXT = "I keep a folder for my records. Please process the records and export the summary."


def _reading(f, goal="process folder records", role="folder to records"):
    action = f.items[-1]["fragment_id"]
    main = dict(goal=goal, relation=role, constraints=[], fragment_id=action)
    extra = dict(goal="export summary", relation="inputs to result", constraints=[], fragment_id=action)
    return dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=action,
        goal=goal,
        relation=role,
        constraints=[],
        constraint_evidence=[],
        coverage=[dict(item="export the summary", fragment_id=action)],
        subquestions=[main, extra],
        requested_sources=[],
        unresolved_discriminators=[],
    )


def _choice(request, index):
    return dict(proposal_sha256=request["proposal_sha256"], choice_sha256=request["payload"]["options"][index]["choice_sha256"])


def _resolve(f, a, b, vote, restrictions=None):
    calls = []

    def answer(role, tier, system, user, **kwargs):
        calls.append(role)
        assert not kwargs["repair_json"]
        if len(calls) <= 2:
            return deepcopy(a if role == "fa" else b)
        req = json.loads(user)
        assert digest(req["payload"]) == req["proposal_sha256"]
        assert req["payload"]["fragments"] == f.items
        assert req["payload"]["restrictions"] == sorted(restrictions or [])
        assert req["payload"]["action_fragment_id"] == a["action_fragment_id"]
        assert {o["choice_sha256"] for o in req["payload"]["options"]} == {
            digest({k: o[k] for k in ("goal", "relation", "subquestions")}) for o in req["payload"]["options"]
        }
        assert "verifier" not in req and "fa" not in req
        result = vote(role, req)
        check_local(result, kwargs["response_format"]["json_schema"]["schema"])
        return result

    with patch.object(memory_situation.llm, "ask_role_json", side_effect=answer):
        result = memory_situation.resolve_situation(f.task_text, task_scope="owner", constraints=restrictions)
    assert result == beacon.normalize_situation(result)
    assert not result["allow_fallback"]
    return result, calls


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize("repeat", [False, True])
def test_delegation_alias_and_exact_primary_repetition_preserve_identity(swapped, repeat):
    f = TaskFragments(TEXT, "owner")
    a = _reading(f, role="agent for requester")
    b = _reading(f, role="agent for user")
    if not repeat:
        a["subquestions"].pop(0)
    if swapped:
        a, b = b, a
    before = deepcopy((a, b))
    result, calls = _resolve(f, a, b, None, restrictions=["local only"])
    assert calls == ["fa", "verifier"] and (a, b) == before
    assert result["goal"] == "process folder records" and result["relation"] == "agent for requester"
    assert result["constraints"] == ["local only"] and result["coverage"] == ["export the summary"]
    assert len(result["subquestions"]) == 1 + repeat
    assert result["encoding_evidence"]["review"]["alignment"]["method"] == "equivalent"


@pytest.mark.parametrize("mode", ["perspective", "implicit_parent"])
@pytest.mark.parametrize("swapped", [False, True])
def test_dual_alignment_reaches_only_one_confirmed_whole_reading(mode, swapped):
    f = TaskFragments(TEXT, "owner")
    a = _reading(f)
    b = _reading(f, role="assistant on behalf of user") if mode == "perspective" else _reading(f, goal="process records")
    if swapped:
        a, b = b, a
    frames = []

    def confirm(role, req):
        frames.append(req)
        selected = next(i for i, o in enumerate(req["payload"]["options"]) if o["relation"] == "folder to records" and o["goal"] == "process folder records")
        return _choice(req, selected)

    result, calls = _resolve(f, a, b, confirm, restrictions=["local only"])
    assert calls == ["fa", "verifier", "fa", "verifier"] and frames[0] == frames[1]
    assert result["goal"] == "process folder records" and result["relation"] == "folder to records"
    assert result["constraints"] == ["local only"] and len(result["subquestions"]) == 2
    review = result["encoding_evidence"]["review"]
    assert review["fa"] == digest(a) and review["verifier"] == digest(b)
    assert review["alignment"]["method"] == "dual_confirmation"
    assert review["alignment"]["proposal_sha256"] == digest(frames[0]["payload"])
    assert len(set(review["alignment"]["confirmations"].values())) == 2
    corrupted = deepcopy(result)
    corrupted["encoding_evidence"]["review"]["alignment"]["confirmations"]["fa"] = "0" * 64
    with pytest.raises(SituationEncodingError):
        beacon.normalize_situation(corrupted)


@pytest.mark.parametrize("mode", ["none", "stale", "unlisted", "refused", "split", "extra", "empty", "wrong_type", "first_only"])
def test_unconfirmed_alignment_does_not_open_an_address(mode):
    f = TaskFragments(TEXT, "owner")
    a, b = _reading(f), _reading(f, goal="process records")
    votes = []

    def confirm(role, request):
        votes.append(role)
        out = _choice(request, 0)
        if mode == "stale":
            out["proposal_sha256"] = "0" * 64
        elif mode == "unlisted":
            out["choice_sha256"] = "1" * 64
        elif mode == "refused":
            out["choice_sha256"] = "clarify"
        elif mode == "split" and role == "verifier":
            out = _choice(request, 1)
        elif mode == "extra":
            out["edit"] = "replacement"
        elif mode == "empty":
            return None
        elif mode == "wrong_type":
            out["choice_sha256"] = []
        elif mode == "first_only" and role == "verifier":
            return {}
        return out

    with pytest.raises(SituationEncodingError, match="independent_readings_disagree") as rejected:
        agree(f, {"constraints": []}, a, b, confirm_alignment=None if mode == "none" else confirm)
    assert rejected.value.disagreement_fields == ("goal", "subquestions")
    assert votes == ([] if mode == "none" else ["fa", "verifier"])


@pytest.mark.parametrize(
    "change",
    ["opposite", "different_verb", "source", "restriction", "unresolved", "deadline", "part", "missing_part", "moved_part", "scope", "action", "channel"],
)
def test_non_equivalent_content_cannot_be_voted_away(change):
    f = TaskFragments(TEXT, "owner")
    a, b = _reading(f), _reading(f, role="agent for requester")
    anchor = b["action_fragment_id"]
    other = f.items[0]["fragment_id"]
    if change == "opposite":
        b = _reading(f, role="records to folder")
    elif change == "different_verb":
        b = _reading(f, goal="delete folder records")
    elif change == "source":
        b["requested_sources"].append(dict(name="folder", kind="archive", fragment_id=other))
    elif change == "restriction":
        b["constraints"] = ["the records"]
        b["constraint_evidence"] = [dict(constraint="the records", fragment_id=anchor)]
    elif change == "unresolved":
        b["unresolved_discriminators"] = [dict(feature="the summary", fragment_id=anchor)]
    elif change == "deadline":
        b["coverage"] = []
    elif change == "part":
        b["subquestions"][1]["goal"] = "delete summary"
    elif change == "missing_part":
        b["subquestions"].pop()
    elif change == "moved_part":
        b["subquestions"][1]["fragment_id"] = other
    elif change == "scope":
        b = _reading(TaskFragments(TEXT, "someone else"))
    elif change == "action":
        b["action_fragment_id"] = other
    else:
        for reading, mode in ((a, "required"), (b, "forbidden")):
            reading["constraints"] = ["the summary"]
            reading["constraint_evidence"] = [dict(constraint="the summary", fragment_id=anchor, channel="summary", mode=mode)]
    vote = Mock(side_effect=AssertionError("unexpected_vote"))
    for left, right in ((a, b), (b, a)):
        with pytest.raises(SituationEncodingError):
            agree(f, {"constraints": []}, left, right, confirm_alignment=vote)
    vote.assert_not_called()


@pytest.mark.parametrize("context", ["The archive contains entries.", "I have one folder for records. I have a second folder for records."])
def test_parent_reading_needs_one_source_anchor(context):
    f = TaskFragments(context + " Please process the records and export the summary.", "owner")
    vote = Mock()
    with pytest.raises(SituationEncodingError):
        agree(f, {"constraints": []}, _reading(f), _reading(f, goal="process records"), confirm_alignment=vote)
    vote.assert_not_called()
