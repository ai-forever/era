"""Both readers judge both addresses independently. No database or live provider."""

from copy import deepcopy
import json

import pytest

from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA
from era.experience import work_order as orders


TEXT = "For the inner rail of the canal gate at Amara in Summer, give the clearance in cm, number only."


def pair(text=TEXT):
    f = TaskFragments(text, "fixture")
    broad = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=f.items[0]["fragment_id"],
        goal="identify clearance cm",
        relation="canal gate rail to clearance cm",
        constraints=[],
        constraint_evidence=[],
        requested_sources=[],
        coverage=[],
        subquestions=[],
        unresolved_discriminators=[],
    )
    narrow = dict(broad, relation="canal gate inner rail to clearance cm")
    return f, broad, narrow


def reviewers(monkeypatch, decisions):
    seen = []

    def vote(role, speed, system, user, **kwargs):
        assert speed == "fast" and kwargs["repair_json"] is False
        fmt = kwargs["response_format"]["json_schema"]
        assert fmt["name"] == "era_field_alignment_v3" and fmt["strict"]
        body = json.loads(user)
        assert set(body) == {"request", "a", "b"}
        assert all(body[k]["required_inquiry"] == body["request"] for k in ("a", "b"))
        assert all(set(body[k]) == {"required_inquiry", "index"} for k in ("a", "b"))
        seen.append((role, body))
        return {
            k: dict(
                decision="faithful" if body[k]["index"]["relation"] in decisions[role] else "incompatible",
                basis="Original object and units checked.",
            )
            for k in ("a", "b")
        }

    monkeypatch.setattr(orders.llm, "ask_role_json", vote)
    return seen


@pytest.mark.parametrize("both", [True, False])
def test_specific_address_is_retained_and_order_is_irrelevant(monkeypatch, both):
    f, a, b = pair()
    original = deepcopy([a, b])
    yes = {b["relation"]}
    if both:
        yes.add(a["relation"])
    calls = reviewers(monkeypatch, dict(fa=yes, verifier=yes))
    with orders.owner_request(TEXT, observation_lookup=True):
        assert orders.agree_on_field(f, a, b) == (b, b)
        left, right = orders.agree_on_field(f, b, a)
        assert left == right == b and left is not right and left is not b
    assert [a, b] == original
    assert [r for r, _ in calls] == ["fa", "verifier"] * 2
    assert all(v == calls[0][1] for _, v in calls)
    assert calls[0][1]["request"] == TEXT
    assert {calls[0][1][k]["index"]["relation"] for k in "ab"} == {a["relation"], b["relation"]}


def test_no_cross_vote_or_loss_of_specific_modifier(monkeypatch):
    f, a, b = pair()
    for votes in (
        dict(fa={a["relation"]}, verifier={b["relation"]}),
        dict(fa={a["relation"]}, verifier={a["relation"]}),
        dict(fa={a["relation"], b["relation"]}, verifier=set()),
    ):
        seen = reviewers(monkeypatch, votes)
        with orders.owner_request(TEXT, observation_lookup=True):
            assert orders.agree_on_field(f, a, b) is None
        assert len(seen) == 2


@pytest.mark.parametrize(
    "field",
    [
        "constraints",
        "constraint_evidence",
        "requested_sources",
        "coverage",
        "subquestions",
        "unresolved_discriminators",
        "new_permission",
    ],
)
def test_requirements_cannot_be_voted_away(monkeypatch, field):
    f, a, b = pair()
    b[field] = ["only with approval"]
    calls = reviewers(monkeypatch, {})
    with orders.owner_request(TEXT, observation_lookup=True):
        assert orders.agree_on_field(f, a, b) is None
    assert not calls


def test_reject_different_city_object_unit_and_direction(monkeypatch):
    f, a, b = pair()
    calls = reviewers(monkeypatch, {})
    with orders.owner_request(TEXT, observation_lookup=True):
        for left, right, goal in (
            ("amara gate rail", "narva gate rail", "clearance cm"),
            ("canal gate rail", "canal gate pier", "clearance cm"),
            ("canal gate rail", "canal gate outer rail", "clearance cm"),
            ("canal gate rail", "canal gate rail", "clearance mm"),
            ("canal gate rail", "clearance cm", "canal gate rail"),
        ):
            r1 = dict(a, relation=left + " to clearance cm")
            r2 = dict(b, relation=right + " to " + goal, goal="identify " + goal)
            assert orders.agree_on_field(f, r1, r2) is None
        assert orders.agree_on_field(f, a, dict(b, action_fragment_id="unrelated")) is None
        assert orders.agree_on_field(f, a, dict(b, schema="old")) is None
    assert not calls


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        None,
        {"a": {"decision": "faithful", "basis": "ok"}},
        {k: {"decision": "faithful", "basis": ""} for k in "ab"},
        {k: {"decision": "faithful", "basis": "ok", "override": "permitted"} for k in "ab"},
    ],
)
def test_malformed_replies_fail_closed(monkeypatch, invalid):
    f, a, b = pair()
    monkeypatch.setattr(orders.llm, "ask_role_json", lambda *args, **kwargs: invalid)
    with orders.owner_request(TEXT, observation_lookup=True):
        assert orders.agree_on_field(f, a, b) is None


def test_no_declaration_no_rematch():
    f, a, b = pair()
    assert orders.agree_on_field(f, a, b) is None


def test_consensus_flows_into_the_native_sealed_situation(monkeypatch):
    from era.experience import memory_situation

    f, a, b = pair()
    events = []

    def answer(role, speed, system, user, **kwargs):
        schema = kwargs["response_format"]["json_schema"]["name"]
        events.append((schema, role))
        if schema == "beacon_situation_encoding_v4":
            return deepcopy(a if role == "fa" else b)
        if schema == "era_reference_target_v1":
            return dict(decision="abstain", name="", fragment_id="", action_fragment_id="")
        assert schema == "era_field_alignment_v3"
        proposal = json.loads(user)
        assert proposal["request"] == f.task_text
        return {
            key: dict(
                decision="faithful" if proposal[key]["index"] == b and proposal[key]["required_inquiry"] == TEXT else "incompatible", basis="rail component"
            )
            for key in ("a", "b")
        }

    monkeypatch.setattr(orders.llm, "ask_role_json", answer)
    with orders.owner_request(TEXT, observation_lookup=True):
        result = memory_situation.resolve_situation(TEXT, task_scope="fixture")
    assert result["relation"] == b["relation"]
    assert result["encoding_evidence"]["review"]["action"]["source_quote"] == TEXT
    assert result["facts"] == {} and not result["allow_fallback"]
    assert events == [
        (name, role) for name in ("beacon_situation_encoding_v4", "era_reference_target_v1", "era_field_alignment_v3") for role in ("fa", "verifier")
    ]


def test_named_participants_cannot_swap_roles_inside_longer_coordinates(monkeypatch):
    text = "What is the fare from Amara station to Mizar station?"
    f, a, b = pair(text)
    a.update(goal="identify mizar fare", relation="amara station to mizar fare")
    b.update(goal="identify amara fare", relation="mizar station to amara fare")
    calls = reviewers(monkeypatch, {})
    with orders.owner_request(text, observation_lookup=True):
        assert orders.agree_on_field(f, a, b) is None
        assert orders.agree_on_field(f, b, a) is None
    assert not calls


def test_temporal_qualifier_preserved_in_both_complete_requests(monkeypatch):
    text = "Following the revision of the ledger at Kira, which Spring item is on record?"
    f, a, b = pair(text)
    a.update(goal="identify item", relation="ledger to item")
    b.update(goal="identify spring item", relation="ledger to spring item")
    votes = {b["relation"]}
    seen = reviewers(monkeypatch, dict(fa=votes, verifier=votes))
    with orders.owner_request(text, observation_lookup=True):
        assert orders.agree_on_field(f, a, b) == (b, b)
    assert all(packet[key]["required_inquiry"] == text for role, packet in seen for key in ("a", "b"))


@pytest.mark.parametrize("kind", ["possession", "stream"])
@pytest.mark.parametrize("veto", [False, True])
def test_one_complete_nested_owner_needs_two_votes(monkeypatch, kind, veto):
    if kind == "possession":
        text = TEXT
        f, _, b = pair()
        a = dict(b, relation="canal gate's inner rail to clearance cm")
    else:
        text = "Which transit fee applies to outbound cargo at the river terminal at Belville?"
        f, a, b = pair(text)
        a.update(goal="identify transit fee", relation="outbound cargo to transit fee")
        b.update(goal="identify outbound cargo transit fee", relation="river terminal to outbound cargo transit fee")
    both = {a["relation"], b["relation"]}
    seen = reviewers(monkeypatch, {"fa": both, "verifier": {a["relation"]} if veto else both})
    with orders.owner_request(text, observation_lookup=True):
        assert orders.agree_on_field(f, a, b) == (None if veto else (b, b))
        assert orders.agree_on_field(f, b, a) == (None if veto else (b, b))
    assert len(seen) == 4


def test_nested_relation_does_not_authorize_swaps(monkeypatch):
    subject = "Which transit fee applies to outbound cargo at the river terminal at Belville?"
    calls = reviewers(monkeypatch, {})
    for text, kind, field in [
        (subject, "road terminal", "transit fee"),
        (subject, "river terminal", "inbound fee"),
        (subject + " Compare inbound cargo.", "river terminal", "transit fee"),
    ]:
        f, a, b = pair(text)
        a.update(goal="identify transit fee", relation="outbound cargo to transit fee")
        b.update(goal="identify outbound cargo " + field, relation=kind + " to outbound cargo " + field)
        with orders.owner_request(text, observation_lookup=True):
            assert orders.agree_on_field(f, a, b) is None
    assert not calls
