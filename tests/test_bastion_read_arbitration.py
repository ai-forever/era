"""Production read path with explicit owner modes and deterministic local answers."""

from copy import deepcopy
import json

import pytest

from era.core.decision_policy import decision_mode
from era.core.instruction_review import seal_review, validate_review
from era.core.read_arbitration import arbitration_context
from era.core.read_paraphrase import is_semantic
from era.core.situation_schema import SituationEncodingError
from era.experience import beacon, memory_situation as ms, work_order as orders
from era.foundation.runtime_io import digest
from era.models.codex_schema import check_local
from tests.test_dual_label_approval import inputs
from tests.test_semantic_address_arbitration import pair
from tests.test_work_contract import contract

TEXT = "We booked the concert upstairs in row B. How do we find our reassigned seats downstairs?"
QUESTION = "Which location do you mean?"


def rows(text=TEXT):
    f, a, b = inputs(text=text)
    for row in (a, b):
        row.update(action_fragment_id=f.items[-1]["fragment_id"], goal="find seats", relation="concertgoers to their reassigned seats")
    b.update(goal="locate reassigned seats")
    return f, a, b


def install(monkeypatch, a, b, vote="verifier", question="", first="", bad=None, strict=True):
    calls = []

    def reply(role, tier, system, user, **opts):
        assert not opts["repair_json"] and tier == "fast"
        req = json.loads(user)
        fmt = opts["response_format"]["json_schema"]
        calls.append((role, req, fmt))
        if fmt["name"] == "era_fa_read_arbitration_v1":
            assert role == "fa" and digest(req["payload"]) == req["proposal_sha256"]
            data = dict(proposal_sha256=req["proposal_sha256"], decision=vote, question=question, basis="Checked the binding and both readings.")
            if bad:
                data.update(bad)
        else:
            data = deepcopy(a if role == "fa" else b)
            fields = fmt["schema"]["properties"]
            if "basis" in fields:
                data.setdefault("basis", role + " concrete finding")
            if "disposition" in fields:
                data.setdefault("disposition", "read")
            if "question" in fields:
                assert role == "fa"
                data["question"] = first
        if strict:
            check_local(data, fmt["schema"])
        return data

    monkeypatch.setattr(ms.llm, "ask_role_json", reply)
    return calls


def run(text=TEXT):
    return ms.resolve_situation(text, task_scope="user-one")


@pytest.mark.parametrize("role", ["fa", "verifier"])
def test_multifragment_request_and_receipt(monkeypatch, role):
    f, a, b = rows()
    calls = install(monkeypatch, a, b, role)
    with decision_mode("bastion"), arbitration_context() as events:
        result = run()
    assert [r for r, *_ in calls] == ["fa", "verifier", "fa"]
    assert events[0]["decision"] == role and result["goal"] == (a if role == "fa" else b)["goal"]
    payload = calls[-1][1]["payload"]
    assert payload["request"] == TEXT and payload["fragments"] == f.items
    assert payload["fa"]["basis"] == "fa concrete finding"
    assert payload["verifier"]["basis"] == "verifier concrete finding"
    assert payload["disagreement_fields"] == ["goal"]
    assert not result["allow_fallback"] and not is_semantic(result)
    assert result == beacon.normalize_situation(result)
    receipt = result["encoding_evidence"]["review"]["arbitration"]
    assert receipt["response_sha256"] == events[0]["response_sha256"]
    receipt["decision"] = "fa" if role == "verifier" else "verifier"
    seal_review(result)
    with pytest.raises(SituationEncodingError):
        validate_review(result)


def test_atomic_fact_cannot_select_actions(monkeypatch):
    f, a, b = pair()
    install(monkeypatch, a, b)
    with decision_mode("bastion"), arbitration_context():
        assert is_semantic(run(f.task_text))


def test_keep_stronger_constraints_sources_and_subquestions(monkeypatch):
    f, a, b = rows("Summarize Vega using JSON. Verify totals.")
    fid = f.items[0]["fragment_id"]
    a.update(action_fragment_id=fid)
    b.update(
        action_fragment_id=fid,
        constraints=["using JSON"],
        constraint_evidence=[dict(constraint="using JSON", fragment_id=fid)],
        coverage=[dict(item="Verify totals", fragment_id=f.items[1]["fragment_id"])],
        requested_sources=[dict(name="Vega", kind="app", fragment_id=fid)],
        subquestions=[
            dict(goal="summarize", relation="report to summary", constraints=["using JSON"], fragment_id=fid),
            dict(goal="verify", relation="report to totals", constraints=[], fragment_id=f.items[1]["fragment_id"]),
        ],
    )
    monkeypatch.setattr(ms, "_source_exclusions", lambda s, _: ({}, {}))
    with decision_mode("bastion"), arbitration_context():
        calls = install(monkeypatch, a, b)
        result = ms.resolve_situation(f.task_text, task_scope="user-one", constraints=["owner bound"])
        assert calls[-1][1]["payload"]["eligible_readings"] == ["verifier"]
        assert result["constraints"] == ["owner bound", "using json"]
        assert result["coverage"] == ["verify totals"] and len(result["subquestions"]) == 2
        assert result["encoding_evidence"]["review"]["sources"][0]["name"] == "Vega"
        install(monkeypatch, a, b, "fa", strict=False)
        with pytest.raises(SituationEncodingError):
            run(f.task_text)


@pytest.mark.parametrize(
    "bad", [{"proposal_sha256": "0" * 64}, {"extra": "arbitrary"}, {"basis": ""}, {"decision": "accept"}, {"decision": "reject"}, {"question": "unexpected"}]
)
def test_failure_never_falls_through_to_catalog(monkeypatch, bad):
    _, a, b = rows()
    calls = install(monkeypatch, a, b, bad=bad, strict=False)
    monkeypatch.setattr(ms, "_source_exclusions", lambda *_: pytest.fail("no lookup"))
    with decision_mode("bastion"), arbitration_context() as events, pytest.raises(SituationEncodingError) as err:
        run()
    assert events[0]["decision"] == "reject" and len(calls) == 3 and not err.value.catalog_evidence
    assert err.value.response_sha256 == events[0]["response_sha256"]


@pytest.mark.parametrize("at_start", [False, True])
def test_ask_and_explicit_retry_both_readers(monkeypatch, at_start):
    _, a, b = rows()
    with decision_mode("bastion"):
        calls = install(monkeypatch, a, b, "clarify", QUESTION, first=QUESTION if at_start else "")
        with arbitration_context() as events, pytest.raises(SituationEncodingError):
            run()
        assert len(calls) == (1 if at_start else 3)
        assert events[0]["decision"] == "clarify" and events[0]["question"] == QUESTION
        history = [dict(question=QUESTION, answer="Our new seats", final=True)]
        calls = install(monkeypatch, a, b)
        with arbitration_context(history):
            run()
        assert calls[0][1] == calls[1][1] and calls[0][1]["worker_clarifications"] == history
        assert "question" not in calls[0][2]["schema"]["properties"]
        assert calls[-1][1]["payload"]["worker_clarifications"] == history
        assert "clarify" not in calls[-1][2]["schema"]["properties"]["decision"]["enum"]
        install(monkeypatch, a, b, "clarify", QUESTION, strict=False)
        with arbitration_context(history) as events, pytest.raises(SituationEncodingError):
            run()
        assert events[0]["decision"] == "reject"


@pytest.mark.parametrize("role", ["fa", "verifier"])
def test_work_order_stays_pinned(monkeypatch, role):
    spec = contract()
    text = spec.bind([{"location": "num", "qty": 2}])
    yes = dict(decision="faithful", basis="Same inputs and operator.")
    no = dict(decision="incompatible", basis="Was the operator changed?")
    a, b = (yes, no) if role == "fa" else (no, yes)
    calls = install(monkeypatch, a, b, role)
    history = [dict(question=QUESTION, answer="warehouse A")]
    with decision_mode("bastion"), orders.owner_request(text, order=spec), arbitration_context(history):
        result = run(text)
    assert [r for r, *_ in calls] == ["fa", "verifier", "fa"]
    assert calls[0][1] == calls[1][1] and calls[0][1]["worker_clarifications"] == history
    payload = calls[-1][1]["payload"]
    assert payload["request"] == text and payload["proposal"]["invocation"] == spec.invocation(text)
    assert payload["proposal"]["contract"] == spec.as_dict() and payload["eligible_readings"] == [role]
    assert payload["fa"] == a and payload["verifier"] == b
    assert result["goal"] == spec.address["goal"] and not result["facts"]
    assert result["encoding_evidence"]["review"]["arbitration"]["kind"] == "work_order"
    validate_review(result)


@pytest.mark.parametrize("vote", ["clarify", "fa"])
def test_two_negative_votes_never_authorize_work_order(monkeypatch, vote):
    spec = contract()
    text = spec.bind([{"location": "num", "qty": 2}])
    no = dict(decision="incompatible", basis="Ambiguous.")
    calls = install(monkeypatch, no, no, vote, QUESTION if vote == "clarify" else "", strict=vote == "clarify")
    with decision_mode("bastion"), orders.owner_request(text, order=spec), arbitration_context() as events:
        with pytest.raises(SituationEncodingError):
            run(text)
    assert calls[-1][1]["payload"]["eligible_readings"] == []
    assert events[0]["decision"] == ("clarify" if vote == "clarify" else "reject")


def test_work_order_clarify_before_agreement(monkeypatch):
    spec = contract()
    text = spec.bind([{"location": "num", "qty": 2}])
    yes = dict(decision="faithful", basis="Needs a detail.")
    calls = install(monkeypatch, yes, yes, first=QUESTION)
    with decision_mode("bastion"), orders.owner_request(text, order=spec), arbitration_context() as events:
        with pytest.raises(SituationEncodingError):
            run(text)
    assert len(calls) == 1 and events[0]["question"] == QUESTION


@pytest.mark.parametrize("mode", ["solo", "anarchy", "strict", "soft"])
def test_no_protocol_change_in_other_modes(monkeypatch, mode):
    _, a, _ = rows()
    calls = install(monkeypatch, a, a)
    with decision_mode(mode), arbitration_context() as events:
        run()
    assert not events and len(calls) == 2
    assert "basis" not in calls[0][2]["schema"]["properties"]


def test_final_fa_can_refuse_before_verifier_even_on_agreement(monkeypatch):
    _, a, _ = rows()
    history = [dict(question=QUESTION, answer="unknown", final=True)]
    calls = install(monkeypatch, dict(a, disposition="reject"), a)
    with decision_mode("bastion"), arbitration_context(history) as events, pytest.raises(SituationEncodingError):
        run()
    assert len(calls) == 1 and events[0]["decision"] == "reject"
    assert events[0]["basis"] == "fa concrete finding"


def test_final_work_order_can_be_verified_after_clarification(monkeypatch):
    spec = contract()
    text = spec.bind([{"location": "num", "qty": 2}])
    yes = dict(decision="faithful", basis="Same required operator and locations.")
    calls = install(monkeypatch, yes, yes)
    history = [dict(question=QUESTION, answer="unknown", final=True)]
    with decision_mode("bastion"), orders.owner_request(text, order=spec), arbitration_context(history) as events:
        result = run(text)
    assert result["goal"] == spec.address["goal"] and len(calls) == 2 and not events


def test_repeated_question_cannot_begin_another_interview(monkeypatch):
    _, a, b = rows()
    history = [dict(question=QUESTION, answer="My seats")]
    calls = install(monkeypatch, a, b, "clarify", QUESTION.upper())
    with decision_mode("bastion"), arbitration_context(history) as events, pytest.raises(SituationEncodingError):
        run()
    assert len(calls) == 3 and events[0]["decision"] == "reject"


def test_reversed_participants_have_no_positive_choice(monkeypatch):
    f, a, b = rows("Find the fare between Amara and Mizar.")
    a.update(goal="identify mizar fare", relation="amara station to mizar fare")
    b.update(goal="identify amara fare", relation="mizar station to amara fare")
    calls = install(monkeypatch, a, b, "clarify", "Which direction?")
    with decision_mode("bastion"), arbitration_context() as events, pytest.raises(SituationEncodingError):
        run(f.task_text)
    assert events[0]["decision"] == "clarify" and calls[-1][1]["payload"]["eligible_readings"] == []
