"""Independent application identification after both readers omit the source. Real owner and borrow receipts."""

from __future__ import annotations

import hashlib
import json
import time

import pytest

from era.experience import borrows, memory
from era.foundation.runtime_io import digest
from era.models.model_role_transport import active_role
from tests import test_catalog_disagreement as disagreement

lab = disagreement.lab
profile = lab.profile
pytestmark = lab.pytestmark


def _donor(profile, monkeypatch, text):
    create, _, model = profile
    network = lab._owner(create)
    model.seed = ("invoice", "locate invoice documentation", [], [], "")
    disagreement._signed_conditions(model, monkeypatch)
    ref = disagreement._publish(network, text)
    return create, model, ref


def _reference_reviews(model, monkeypatch, case):
    """Only transport responses are synthetic. Record what all four roles actually received."""
    readings, reviews = disagreement._readers(model, monkeypatch, "neither")
    complete = model.complete
    dual, targets = [], []

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        role = active_role.get()
        if "[REFERENCE TARGET]" not in system:
            response = complete(request, deadline=deadline, is_active=is_active)
            if "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" in system:
                prompt = json.loads(user)
                # The last fragment is the action. All prior fragments supply context only.
                action = prompt["fragments"][-1]["fragment_id"]
                message = response["choices"][0]["message"]
                answer = json.loads(message["content"])
                answer["action_fragment_id"] = action
                for part in answer["subquestions"]:
                    part["fragment_id"] = action
                message["content"] = json.dumps(answer)
                dual.append((role, prompt))
            return response

        assert is_active() and time.time() < deadline
        model.counts += 1
        schema = request["response_format"]["json_schema"]
        assert schema["name"] == "era_reference_target_v1" and schema["strict"] is True
        prompt = json.loads(user)
        answer = dict(decision="target_app", name="Billing", fragment_id=prompt["fragments"][0]["fragment_id"], action_fragment_id=prompt["action_fragment_id"])
        if case == "split" and role == "verifier":
            answer["name"] = "Archive"
        elif case == "abstain" and role == "fa":
            answer.update(decision="abstain", name="", fragment_id="")
        elif case == "wrong-case":
            answer["name"] = "billing"
        elif case == "wrong-action":
            answer["action_fragment_id"] = "f" + "0" * 24
        elif case == "incomplete":
            del answer["name"]
        targets.append((role, prompt, answer))
        return dict(
            choices=[dict(message=dict(role="assistant", content=json.dumps(answer)), finish_reason="stop")],
            usage=dict(prompt_tokens=30, completion_tokens=25),
            _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
        )

    monkeypatch.setattr(model, "complete", respond)
    return readings, reviews, dual, targets


def _request(network, session, text, trace):
    readings, reviews, dual, targets = trace
    start = len(targets)
    _, opened, query, delivery = lab._open(network, session, text)
    assert readings[start:] == [[], []] and not reviews
    assert [r[0] for r in dual[start:]] == ["fa", "verifier"]
    assert [r[0] for r in targets[start:]] == ["fa", "verifier"]
    prompt = dual[start][1]
    assert dual[start + 1][1] == prompt
    context = prompt["era_worker_context"]
    assert context["frame"]["task_id"] == opened["task_id"] and context["frame"]["worker_id"]
    fragments = prompt["fragments"]
    assert " ".join(row["text"] for row in fragments) == text
    expected = dict(fragments=fragments, action_fragment_id=fragments[-1]["fragment_id"], era_worker_context=context)
    # No proposed target, other ballot, previous journal or card text is provided to either reviewer.
    assert targets[start][1] == targets[start + 1][1] == expected
    assert "Private attempt" not in json.dumps(expected) and "billing.list_invoices" not in json.dumps(expected)
    frozen = disagreement._empty_execution(delivery, disagreement._GOAL)
    return query, delivery, frozen, [entry[2] for entry in targets[start:]]


def _proof(delivery, text, answers):
    assert len(answers) == 2 and answers[0] == answers[1]
    proof = dict(app="billing", task_sha256=hashlib.sha256(text.encode()).hexdigest(), readers=[False, False], target_review_sha256=digest(answers))
    assert delivery["availability"]["catalog_evidence"] == proof


@pytest.mark.parametrize("text", [disagreement._TASK, "Use Billing. Review the invoices."])
def test_dual_target_reference_is_scoped_replayable_and_revocable(profile, monkeypatch, text):
    create, model, ref = _donor(profile, monkeypatch, text)
    trace = _reference_reviews(model, monkeypatch, "agree")
    network = lab._owner(create)
    query, delivery, frozen, answers = _request(network, "second", text, trace)
    _proof(delivery, text, answers)
    (hint,) = delivery["advisories"]
    assert (hint["id"], hint["version"]) == (ref["id"], ref["version"])
    assert delivery["ready_to_execute"] is False and delivery["complete_for_known_graph"] is False
    assert hint["mode"] == "advice_only" and hint["executable"] is False
    assert "billing.list_invoices, billing.show_invoice" in hint["body"] and "documentation only" in hint["body"]
    assert "Private attempt" not in json.dumps(hint) and "Incomplete" not in json.dumps(hint)
    assert hint["content_sha256"] == hashlib.sha256(hint["body"].encode()).hexdigest()

    changed = "Review recent invoices in Billing."
    _, unrelated, _, other_answers = _request(network, "different", changed, trace)
    _proof(unrelated, changed, other_answers)
    assert unrelated["borrow_id"] != delivery["borrow_id"] and not unrelated["advisories"]
    assert answers[0]["action_fragment_id"] != other_answers[0]["action_fragment_id"]

    calls = model.counts
    for revoked in (False, True):
        if revoked:
            assert memory.revoke(ref["id"], "Withdraw synthetic reference")["revoked"]
        for restart in (False, True):
            if restart:
                network = lab._owner(create)
            replay = network.dispatch("client", query)
            assert replay["borrow_id"] == delivery["borrow_id"] and replay["availability"] == delivery["availability"]
            assert disagreement._empty_execution(replay, disagreement._GOAL) == frozen
            assert model.counts == calls
            if revoked:
                assert not replay["advisories"]
            else:
                assert replay == delivery
    _, _, _, fresh = lab._open(network, "after-withdrawal", text)
    assert fresh["borrow_id"] != delivery["borrow_id"] and not fresh["advisories"]
    disagreement._empty_execution(fresh, disagreement._GOAL)


@pytest.mark.parametrize(
    "case,text",
    [
        ("split", "Review invoices in Billing and Archive."),
        ("abstain", disagreement._TASK),
        ("wrong-case", disagreement._TASK),
        ("wrong-action", disagreement._TASK),
        ("repeated", "Review invoices in Billing and compare billing."),
        ("substring", "Review invoices in BillingPlus."),
        ("distant", "Use Billing. A new task follows. Review the invoices."),
    ],
)
def test_unconfirmed_reference_never_yields_advice(profile, monkeypatch, case, text):
    create, model, _ = _donor(profile, monkeypatch, text)
    trace = _reference_reviews(model, monkeypatch, case)
    network = lab._owner(create)
    query, denied, frozen, _ = _request(network, "second", text, trace)
    assert not denied["availability"].get("catalog_evidence") and not denied["advisories"]
    calls = model.counts
    assert network.dispatch("client", query) == denied and model.counts == calls
    assert disagreement._empty_execution(denied, disagreement._GOAL) == frozen


def test_incomplete_target_stops_at_schema_check_without_second_ballot_or_retry(profile, monkeypatch):
    create, model, _ = _donor(profile, monkeypatch, disagreement._TASK)
    readings, reviews, dual, targets = _reference_reviews(model, monkeypatch, "incomplete")
    network = lab._owner(create)
    _, opened, query, denied = lab._open(network, "incomplete", disagreement._TASK)
    assert readings == [[], []] and not reviews
    assert [r[0] for r in dual] == ["fa", "verifier"] and dual[0][1] == dual[1][1]
    (ballot,) = targets
    role, prompt, answer = ballot
    assert role == "fa" and "name" not in answer
    assert prompt["era_worker_context"] == dual[0][1]["era_worker_context"]
    assert prompt["era_worker_context"]["frame"]["task_id"] == opened["task_id"]
    status = denied["availability"]
    assert status["status"] == "unavailable" and status["stage"] == "situation_encoding"
    assert status["error_code"] == "response_schema" and status["automatic_retry"] is False
    assert not status.get("catalog_evidence") and not status.get("disagreement_fields")
    assert not denied["advisories"] and not denied["artifacts"] and not denied.get("ready_to_execute")
    frozen = borrows.delivery_receipt(denied["borrow_id"])
    request = frozen["request"]
    assert request["eligible_versions"] == {} and request["query_enabled"] is False and request["query"] == ""
    assert not request.get("catalog_snapshot") and not request["refresh_snapshot"]["versions"]
    calls = model.counts
    for restart in (False, True):
        if restart:
            network = lab._owner(create)
        assert network.dispatch("client", query) == denied and model.counts == calls
        assert borrows.delivery_receipt(denied["borrow_id"]) == frozen
