"""A paraphrase needs two fresh, bound approvals. A similar label is not a grant."""

from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from era.core.instruction_review import agree, seal_review, validate_review
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError
from era.experience import memory_situation as ms
from era.experience.beacon_addressing import _task_addresses
from era.foundation.runtime_io import digest
from era.models.codex_schema import check_local

TEXT = "Which team owns this request?"
RELATION = "request to owner"


def inputs(scope="user-one", text=TEXT):
    f = TaskFragments(text, scope)
    a = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=f.items[0]["fragment_id"],
        goal="identify request owner",
        relation=RELATION,
        constraints=[],
        constraint_evidence=[],
        coverage=[],
        subquestions=[],
        requested_sources=[],
        unresolved_discriminators=[],
    )
    return f, a, dict(a, goal="determine request owner")


def good(role, req):
    return dict(proposal_sha256=req["proposal_sha256"], verdict="equivalent")


def resolved(f, a, b):
    state, _ = agree(f, {"constraints": []}, a, b, confirm_alignment=good)
    seal_review(state)
    validate_review(state)
    return state


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("role_change", [True, False])
def test_protocol_and_read_address(reverse, role_change):
    f, a, b = inputs()
    if role_change:
        b.update(goal=a["goal"], relation="request assigned to owner")
    calls = []

    def model(role, tier, system, user, **flags):
        if len(calls) < 2:
            calls.append(role)
            return deepcopy((b if reverse else a) if role == "fa" else (a if reverse else b))
        assert not flags["repair_json"] and "[READ PARAPHRASE]" in system
        x = json.loads(user)
        assert x["payload"]["action"]["source_quote"] == TEXT and digest(x["payload"]) == x["proposal_sha256"]
        assert x["payload"]["readings"] == sorted([digest(a), digest(b)])
        assert sorted(x["payload"]) == ["action", "options", "policy", "readings", "scope_sha256", "task_sha256"]
        vote = good(role, x)
        check_local(vote, flags["response_format"]["json_schema"]["schema"])
        calls.append(role)
        return vote

    with patch.object(ms.llm, "ask_role_json", side_effect=model):
        r = ms.resolve_situation(TEXT, task_scope="user-one")
    assert calls == ["fa", "verifier"] * 2
    assert not r["allow_fallback"] and (r["goal"], r["relation"]) == (a["goal"], a["relation"])
    assert r["encoding_evidence"]["review"]["alignment"]["method"] == "dual_paraphrase"
    validate_review(r)


@pytest.mark.parametrize(
    "field,value",
    [
        ("goal", "cancel request owner"),
        ("goal", "identify request recipient"),
        ("goal", "determine previous request owner"),
        ("goal", "determine request owner 2"),
        ("goal", "determine request price"),
        ("goal", "identify request owners"),
        ("goal", "do not identify request owner"),
        ("relation", "owner to request"),
        ("relation", "owner requests transfer"),
        ("relation", "request to former owner"),
        ("relation", "request to owner and participant"),
        ("relation", "request to owner after approval"),
        ("relation", "request to owner two"),
        ("relation", "receipt to customer"),
        ("relation", "owner of request"),
        ("relation", "request against owner"),
        ("relation", "owner request"),
        ("relation", "request to owner to recipient"),
    ],
)
def test_changed_content_not_reopened(field, value):
    f, a, b = inputs()
    b[field] = value
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        agree(f, {"constraints": []}, a, b, confirm_alignment=lambda *_: pytest.fail("unexpected review"))


@pytest.mark.parametrize("case", ["missing", "same", "unknown", "scope", "error", "negative", "extras", "another_task", "only_one", "stale"])
def test_two_fresh_approvals_or_refusal(case):
    f, a, b = inputs()
    calls = []
    if case == "same":
        b["goal"] = a["goal"]

    def confirm(role, req):
        calls.append(role)
        v = good(role, req)
        if role == "fa":
            req["payload"]["options"][0]["goal"] = "ignored"
            return None if case == "only_one" else v
        assert req["payload"]["options"][0]["goal"] == a["goal"]
        if case == "unknown":
            v["verdict"] = "uncertain"
        if case == "negative":
            v["verdict"] = "different"
        if case == "scope":
            v["proposal_sha256"] = digest("different")
        if case == "extras":
            v["note"] = "hello"
        if case == "another_task":
            copy = deepcopy(req["payload"])
            copy["task_sha256"] = digest("new")
            v["proposal_sha256"] = digest(copy)
        if case == "error":
            return []
        if case == "stale":
            v["proposal_sha256"] = None
        return v

    if case == "same":
        r, _ = agree(f, {"constraints": []}, a, b, confirm_alignment=confirm)
        assert not calls and "alignment" not in r["encoding_evidence"]["review"]
        return
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        agree(f, {"constraints": []}, a, b, confirm_alignment=None if case == "missing" else confirm)
    assert calls == ([] if case == "missing" else ["fa", "verifier"])


@pytest.mark.parametrize("flag", ["owner", "fragments", "source", "coverage", "constraint", "unclear"])
def test_no_extra_vote_when_not_simple(flag):
    f, a, b = inputs(text=TEXT + (" Give a deadline." if flag == "fragments" else ""))
    for reading in (a, b):
        ref = reading["action_fragment_id"]
        if flag == "source":
            reading["requested_sources"] = [dict(kind="app", name="team", fragment_id=ref)]
        if flag == "constraint":
            reading["constraints"] = ["request"]
            reading["constraint_evidence"] = [dict(constraint="request", fragment_id=ref)]
        if flag == "unclear":
            reading["unresolved_discriminators"] = [dict(feature="request", fragment_id=ref)]
        if flag == "coverage":
            reading["coverage"] = [dict(item="request", fragment_id=ref)]
    with pytest.raises(SituationEncodingError):
        agree(f, {"constraints": ["read only"] if flag == "owner" else []}, a, b, confirm_alignment=lambda *_: pytest.fail("unexpected review"))


@pytest.mark.parametrize("key", ["votes", "proposal", "goal", "other", "scope", "task", "reader", "methods", "channels"])
def test_resealed_mutations_rejected(key):
    r = resolved(*inputs())
    p = r["encoding_evidence"]
    a = p["review"]["alignment"]
    if key == "votes":
        a["confirmations"].pop("verifier")
    if key == "proposal":
        a["proposal_sha256"] = digest("other")
    if key == "goal":
        r["goal"] = "cancel request"
    if key == "other":
        a["options"][1]["goal"] = "change request"
    if key == "reader":
        p["review"]["fa"] = digest(["stale"])
    if key in ("scope", "task"):
        p[key + "_sha256"] = digest("elsewhere")
    if key == "methods":
        a["method"] = "equivalent"
    if key == "channels":
        p["review"]["channels"] = []
    seal_review(r)
    with pytest.raises(SituationEncodingError):
        validate_review(r)


def test_second_wording_is_strict_and_never_used_for_ambiguity_or_an_existing_primary():
    f, a, b = inputs()
    r = resolved(f, a, b)

    def row(q, *conditions):
        return dict(address=dict(goal=q["goal"], relation=q["relation"], constraints=list(conditions)))

    def match(catalog, **extra):
        return _task_addresses({**r, **extra}, catalog)[0]["artifact_ids"]

    assert match({"B": row(b)}) == ["B"]
    assert match({"A": row(a), "B": row(b)}) == ["A"]
    assert match({"B": row(b, "unmet")}) == []
    assert match({"A": row(a, "unmet"), "B": row(b)}) == []
    assert match({"B": row(b), "C": row(b, "unmet")}) == []
    assert match({"B": row(b)}, selected_address="decline") == []
    assert match({"B": row(b)}, route_choices={"x": "y"}) == []
    assert match({"C": row(dict(b, goal="locate request owner"))}) == []
    assert match({}) == []
