"""Independent application identification after both readers omit the source. Real owner and borrow receipts."""

from __future__ import annotations

import hashlib
import json
import time

import pytest

from era.core.decision_policy import decision_mode, explicit_bastion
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


def _legacy_owner(create, monkeypatch):
    """Use the supported strict Python policy only at the get_slice boundary.

    The network owner always starts a Bastion scope. Nest the old caller's
    decision policy for this read, leaving the full service, authorization,
    durable borrows, advice construction and replay checks intact.
    """
    network = lab._owner(create)
    service = network.owner.service
    monkeypatch.setattr(service, "get_slice", decision_mode("strict")(service.get_slice))
    return network


def _legacy_empty_execution(delivery):
    native = disagreement._empty_execution(delivery)
    status = delivery["availability"]
    assert status["status"] == "unavailable" and status["stage"] == "situation_encoding"
    assert status["error_code"] == "independent_readings_disagree" and status["automatic_retry"] is False
    assert status["disagreement_fields"] == disagreement._GOAL
    request = native["request"]
    assert request["eligible_versions"] == {} and request["query_enabled"] is False and request["query"] == ""
    pinned = request["refresh_snapshot"]
    assert all(pinned[key] == {} for key in ("versions", "hashes", "contracts", "source_sections", "weights"))
    return native


def _reference_reviews(model, monkeypatch, case, *, decision=None):
    """Only transport responses are synthetic. Record what all four roles actually received."""
    audit = disagreement._readers(model, monkeypatch, "neither", decision)
    complete = model.complete
    dual, targets = [], []

    def respond(request, *, deadline, is_active):
        system, user = [m["content"] for m in request["messages"][:2]]
        role = active_role.get()
        assert "[MANDATORY SOURCE REVIEW]" not in system
        if "[BASTION FINAL READ]" in system:
            assert decision is not None and explicit_bastion()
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
                assert explicit_bastion() is (decision is not None)
                assert audit.readers[-1][0] == role
                audit.readers[-1] = (role, answer)
                dual.append((role, prompt))
            return response

        assert decision is None and not explicit_bastion()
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
    return audit, dual, targets


def _request(network, session, text, trace):
    audit, dual, targets = trace
    start = len(targets)
    _, opened, query, delivery = lab._open(network, session, text)
    assert [r["requested_sources"] for _, r in audit.readers[start:]] == [[], []] and not audit.decisions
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
    frozen = _legacy_empty_execution(delivery)
    return query, delivery, frozen, [entry[2] for entry in targets[start:]]


def _proof(delivery, text, answers):
    assert len(answers) == 2 and answers[0] == answers[1]
    proof = dict(app="billing", task_sha256=hashlib.sha256(text.encode()).hexdigest(), readers=[False, False], target_review_sha256=digest(answers))
    assert delivery["availability"]["catalog_evidence"] == proof


@pytest.mark.parametrize("text", [disagreement._TASK, "Use Billing. Review the invoices."])
def test_dual_target_reference_is_scoped_replayable_and_revocable(profile, monkeypatch, text):
    create, model, ref = _donor(profile, monkeypatch, text)
    trace = _reference_reviews(model, monkeypatch, "agree")
    network = _legacy_owner(create, monkeypatch)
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
                network = _legacy_owner(create, monkeypatch)
            replay = network.dispatch("client", query)
            assert replay["borrow_id"] == delivery["borrow_id"] and replay["availability"] == delivery["availability"]
            assert _legacy_empty_execution(replay) == frozen
            assert model.counts == calls
            if revoked:
                assert not replay["advisories"]
            else:
                assert replay == delivery
    _, _, _, fresh = lab._open(network, "after-withdrawal", text)
    assert fresh["borrow_id"] != delivery["borrow_id"] and not fresh["advisories"]
    _legacy_empty_execution(fresh)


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
    network = _legacy_owner(create, monkeypatch)
    query, denied, frozen, _ = _request(network, "second", text, trace)
    assert not denied["availability"].get("catalog_evidence") and not denied["advisories"]
    calls = model.counts
    assert network.dispatch("client", query) == denied and model.counts == calls
    assert _legacy_empty_execution(denied) == frozen


def test_incomplete_target_stops_at_schema_check_without_second_ballot_or_retry(profile, monkeypatch):
    create, model, _ = _donor(profile, monkeypatch, disagreement._TASK)
    audit, dual, targets = _reference_reviews(model, monkeypatch, "incomplete")
    network = _legacy_owner(create, monkeypatch)
    _, opened, query, denied = lab._open(network, "incomplete", disagreement._TASK)
    assert [r["requested_sources"] for _, r in audit.readers] == [[], []] and not audit.decisions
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
            network = _legacy_owner(create, monkeypatch)
        assert network.dispatch("client", query) == denied and model.counts == calls
        assert borrows.delivery_receipt(denied["borrow_id"]) == frozen


@pytest.mark.parametrize("decision", ["verifier", "reject"])
def test_bastion_final_fa_limits_catalog_advice_to_signed_exact_repeat(profile, monkeypatch, decision):
    """Neither an accepted reading nor a refusal opens the legacy target ballot."""
    text = "Use Billing. Review the invoices."
    create, model, ref = _donor(profile, monkeypatch, text)
    audit, dual, targets = _reference_reviews(model, monkeypatch, "agree", decision=decision)
    network = lab._owner(create)
    _, opened, query, delivery = lab._open(network, "bastion", text)
    assert network.owner.memory_mode == "bastion"
    assert [role for role, _ in dual] == ["fa", "verifier"] and dual[0][1] == dual[1][1]
    assert dual[0][1]["era_worker_context"]["frame"]["task_id"] == opened["task_id"]
    assert [r["requested_sources"] for _, r in audit.readers] == [[], []]
    ((packet, verdict),) = audit.decisions
    assert packet["request"] == text and packet["disagreement_fields"] == disagreement._GOAL
    assert packet["eligible_readings"] == ["verifier"]
    assert verdict["decision"] == delivery["fa_read"] == decision
    assert not targets
    assert delivery["artifacts"] == [] and not delivery.get("ready_to_execute") and not delivery.get("execution_plan")
    key = opened["observation_scope"]["task_key"]
    bid = network.owner.service.session_task(network.sid, key)["borrow_id"]
    receipt = borrows.delivery_receipt(bid)
    assert not receipt["request"].get("catalog_snapshot")
    if decision == "reject":
        assert delivery["state"] == "declined" and "borrow_id" not in delivery and not delivery["automatic_retry"]
        assert delivery["advisories"] == [] and delivery["delivery_decision"] == "no"
        audit.assert_blocked(receipt)
        assert not receipt["request"]["query_enabled"] and receipt["request"]["query"] == ""
    else:
        assert delivery["borrow_id"] == bid and not delivery.get("availability")
        assert disagreement._empty_execution(delivery) == receipt
        situation = receipt["request"]["situation"]
        audit.assert_bound(situation)
        assert situation["encoding_evidence"]["review"]["sources"] == []
        assert situation["goal"] == packet["verifier"]["goal"] and not situation["source_conflicts"]
        # A resolved reading can use the normal exact-repeat path. The
        # signed host catalogue provides the hint, never a new task source.
        (hint,) = delivery["advisories"]
        assert delivery["delivery_decision"] == "yes" and not delivery["complete_for_known_graph"]
        assert hint["mode"] == "advice_only" and hint["executable"] is False
        assert (hint["id"], hint["version"]) == (ref["id"], ref["version"])
        assert "billing.list_invoices, billing.show_invoice" in hint["body"] and "documentation only" in hint["body"]
        assert "Private attempt" not in json.dumps(hint) and "Incomplete" not in json.dumps(hint)
        assert hint["content_sha256"] == hashlib.sha256(hint["body"].encode()).hexdigest()
    calls = model.counts
    assert network.dispatch("client", query) == delivery
    network = lab._owner(create)
    assert network.dispatch("client", query) == delivery
    assert borrows.delivery_receipt(bid) == receipt and model.counts == calls
    assert not targets and len(audit.decisions) == 1

    if decision == "verifier":
        # The same public catalogue cannot carry across a change in the
        # requested application, a missing name, or a different task.
        changes = (
            "Use Billing. Review the recent invoices.",
            "Review the invoices.",
            "Use Archive. Review the invoices.",
            "Review invoices in Billing and Archive.",
        )
        for i, request in enumerate(changes):
            _, _, _, changed = lab._open(network, f"different-{i}", request)
            assert changed["fa_read"] == "verifier" and changed["borrow_id"] != bid and not changed.get("availability")
            assert changed["advisories"] == [] and changed["delivery_decision"] == "no"
            audit.assert_bound(disagreement._empty_execution(changed)["request"]["situation"])
            assert audit.decisions[-1][0]["request"] == request
            assert not targets and len(audit.decisions) == i + 2

        calls = model.counts
        assert memory.revoke(ref["id"], "Withdraw synthetic reference")["revoked"]
        replay = network.dispatch("client", query)
        assert replay["borrow_id"] == bid and replay["fa_read"] == "verifier"
        assert replay["advisories"] == [] and replay["delivery_decision"] == "no"
        assert disagreement._empty_execution(replay) == receipt and model.counts == calls
