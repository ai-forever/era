"""Offline regression checks for addressed report review, practice and public receipts."""

from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from era.experience import borrows, judges, operations, policy, practice_verify, reports, verifier
from era.foundation import config
from era.foundation.runtime_io import canonical
from era.hosts.network_owner import _publication_receipt
from era.hosts.report_receipts import report_receipt
from era.storage import database as db


def _resolution(n):
    return {"complete": True, "resolved": [{"ref": f"journal:{n}", "excerpt": str(n)}]}


def test_citations_are_atomic_and_packet_order_is_independent_of_storage_order():
    journal = canonical(["1" * 5000, "2" * 5000, "3" * 9000])
    refs = {"C": _resolution(3), "B": _resolution(2), "A": _resolution(1), "D": _resolution(2)}
    packets, omitted = verifier.application_journal_batches(journal, refs, 8000)
    assert (packets, omitted) == verifier.application_journal_batches(journal, dict(reversed(list(refs.items()))), 8000)
    assert [bindings for _, bindings in packets] == [{"A": [1]}, {"B": [2], "D": [2]}]
    assert all(len(canonical(packet)) <= 8000 for packet, _ in packets)
    assert omitted == {"C": "cited_journal_exceeds_budget"}
    assert verifier.application_journal(journal, refs, 8000)[1] == {"A": [1]}
    broad = {"complete": True, "resolved": [{"ref": "journal", "excerpt": "same text"}]}
    packets, omitted = verifier.application_journal_batches(canonical(["same text" * 600] * 2), {"X": broad}, 8000)
    assert not packets and omitted == {"X": "cited_journal_exceeds_budget"}


def _row(i):
    aid = "ABC"[i - 1]
    report = {"artifact_id": aid, "pre_observations": [], "post_observations": [], "evidence": _resolution(i)["resolved"]}
    return {"id": f"row-{i}", "artifact_id": aid, "artifact_version": 2, "result": "failure" if i == 2 else "success", "report_json": canonical(report)}


@pytest.mark.parametrize("broken_second_packet", [False, True])
def test_practice_keeps_verified_rows_and_explains_pending_rows(broken_second_packet):
    store = Mock()
    store.claimed_reports.return_value = [_row(i) for i in [3, 1, 2]]
    store.execution_result.return_value = {"result": canonical({"journal": ["1" * 5000, "2" * 5000, "3" * 9000]})}
    store.session_evidence.return_value = None
    store.learning_permission.return_value = (1,)
    store.report_learning.return_value = (1,)
    store.apply_verdict.return_value = 1
    store.verified_successes.return_value = [("A",)]
    calls = []

    def respond(*args, **kwargs):
        data = json.loads(args[3])
        (application,) = data["applications"]
        aid = application["report"]["artifact_id"]
        calls.append(aid)
        assert application["cited_journal_indexes"] == [len(calls)]
        if aid == "B" and broken_second_packet:
            return {"assessments": []}
        return {
            "assessments": [
                {
                    "artifact_id": aid,
                    "verdict": "verified",
                    "reason": "PRIVATE verifier prose",
                    "applicability_confirmed": True,
                    "use_confirmed": True,
                    "causal_material_fault": aid == "B",
                }
            ]
        }

    delivery = {"artifacts": [{"id": aid} for aid in "ABC"]}
    scope = SimpleNamespace(budget=SimpleNamespace(attempts=[]), operation_id="ops")
    checkpoint = Mock()
    with (
        patch.object(borrows, "application_delivery", return_value=delivery),
        patch.object(operations, "held_out", return_value=False),
        patch.object(practice_verify.llm, "current_scope", return_value=scope),
        patch.object(practice_verify.llm, "ask_role_json", side_effect=respond),
        patch.object(config, "role_models", return_value=SimpleNamespace(verifier="fake")),
        patch.object(db, "atomic", side_effect=lambda: nullcontext(Mock())),
        patch.object(db, "now", return_value=42),
        patch.object(verifier, "journal_limit", return_value=8000),
        patch.object(policy, "receipt") as record,
        patch.object(practice_verify, "_refresh") as refresh,
    ):
        result = practice_verify._verify_borrow(store, {"id": "b1", "learning_allowed": True}, "t1", "result", True, checkpoint)
    checkpoint.assert_called_once_with(result)
    assert calls == ["A", "B"] and record.call_count == 3
    refresh.assert_called_once_with(["A"] if broken_second_packet else ["A", "B"])
    assert result["status"] == "pending" and result["learning_applied"]
    pub = {"verification": result}
    receipt = report_receipt({"event_id": "id", "seq": 1, "sha256": "a" * 64}, pub, requested=True, outcome="failure")
    visible = receipt["application_verification"]
    assert visible == _publication_receipt(pub)["application_verification"]
    assert visible["pending_artifact_ids"] == (["B", "C"] if broken_second_packet else ["C"])
    a, b, c = visible["assessments"]
    assert a["artifact_version"] == 2 and a["effect"] == "helpful" and a["borrow_id"] == "b1"
    if broken_second_packet:
        assert b["reason_code"] == "verifier_response_invalid" and "effect" not in b
    else:
        assert b["effect"] == "harmful"
    assert c["status"] == "claimed" and c["reason_code"] == "cited_journal_exceeds_budget"
    assert "PRIVATE" not in canonical(visible)


def test_lesson_origin_does_not_depend_on_an_unrelated_application():
    for verification in ({"verified": None, "status": "pending"}, {"verified": None, "status": "completed"}):
        assert reports._lesson_origin(verification, True, "успех") == "опыт"
        assert reports._lesson_origin(verification, True, "неудача") == "гипотеза-из-неудачи"


def _card(aid, goal="orders", status=config.ST_VERIFIED):
    beacon = {
        "schema": "beacon-v1",
        "address": {"goal": goal, "relation": "report", "constraints": []},
        "pre": [],
        "post": [{"id": "sent", "fact": "sent", "op": "eq", "value": True}],
        "dependencies": [],
        "coverage": [],
    }
    return {
        "id": aid,
        "version": 1,
        "panel_epoch": "v1",
        "beacon_json": canonical(beacon),
        "status": status,
        "class_key": "topic",
        "env": "scope",
        "source_task_id": "task-23",
        "retired": False,
        "title": "Orders",
        "body": "use this procedure",
        "kind": "skill",
        "preconditions": "",
        "valid_from": None,
        "valid_until": None,
    }


def test_group_preview_excludes_foreign_new_rows_and_replays_the_same_corpus():
    candidate = _card("current", status=config.ST_NEW)
    earlier = _card("earlier", status=config.ST_NEW)
    other = _card("unrelated", status=config.ST_NEW)
    match = _card("zz")
    rows = [*[_card(str(i), "other") for i in range(24)], other, earlier, match]
    store = SimpleNamespace(other_active_artifacts=lambda _: rows)
    with patch.object(db, "now", return_value=10):
        assert judges.beacon_neighbors(candidate, store=store)[0]["id"] == "zz"
        with judges.report_neighbors({"earlier": ("v1", config.ST_VERIFIED)}):
            preview = judges.beacon_neighbors(candidate, store=store)
            assert [r["id"] for r in preview[:2]] == ["earlier", "zz"]
            assert all(r["id"] != "unrelated" for r in preview)
            assert earlier["status"] == config.ST_NEW
            earlier.update(status=config.ST_VERIFIED, panel_epoch="transaction")
            assert judges.beacon_neighbors(candidate, store=store) == preview
            for role in judges.JUDGE_HARNESSES:
                evidence = judges._evidence(role, candidate, "JOURNAL", preview)
                assert "task-23" in evidence and "earlier proposal" in evidence
                assert ("JOURNAL" in evidence) == (role == "practical")
            earlier.update(status=config.ST_NEW)
            with pytest.raises(ValueError, match="stale_publication_member"):
                judges.beacon_neighbors(candidate, store=store)
        assert all(r["id"] != "earlier" for r in judges.beacon_neighbors(candidate, store=store))


def test_pending_practice_does_not_hide_an_independent_step_or_a_same_report_conflict(monkeypatch):
    """Run the actual group and panel state machines against a tiny in-memory record fixture."""
    from copy import deepcopy
    from era.experience import beacon_relations, long_experience, worker_context
    from era.models import llm

    state, cards = {}, {}
    repo = Mock()
    repo.task.return_value = {"id": "task-23", "agent_id": "worker", "status": "active", "text": "", "learning_allowed": True}
    repo.borrow.return_value = {"outcome": "успех"}
    repo.artifact.side_effect = lambda aid: dict(cards[aid])
    repo.lock_panel.side_effect = lambda aids: {key: dict(cards[key]) for key in aids}
    repo.state_token.side_effect = lambda aid: cards[aid]["panel_epoch"]
    repo.other_active_artifacts.side_effect = lambda key: [dict(v) for k, v in cards.items() if k != key]
    repo.has_verdict.return_value = repo.has_judgments.return_value = False
    repo.verdict_pair.return_value = []
    repo.prior_publications.return_value = 0

    def assign(status, aid):
        cards[aid].update(status=status, panel_epoch="committed")

    repo.set_status.side_effect = assign

    def create(*args, **kwargs):
        aid = "AB"[len(cards)]
        cards[aid] = dict(_card(aid, status=config.ST_NEW), author_id="worker", body=args[4], origin=kwargs["origin"], supersedes=None)
        return aid

    def typify(raw, *_):
        return dict(kind="skill", title="Orders", body=raw, preconditions="", beacon=json.loads(_card("x")["beacon_json"]))

    def fail(*args, **kwargs):
        raise AssertionError((args, kwargs))

    def fake(module, name, value):
        method = Mock(side_effect=value) if callable(value) else Mock(return_value=value)
        monkeypatch.setattr(module, name, method)
        return method

    for name in ("judge_records", "task_reports", "memory_rows"):
        monkeypatch.setattr(db, name, lambda: repo)
    for name in ("ensure_author", "log"):
        fake(db, name, None)
    fake(db, "now", 1.0)
    fake(db, "atomic", lambda: nullcontext(None))
    fake(operations, "held_out", False)
    fake(operations, "begin", ("op", True, None))
    fake(operations, "data", lambda _: deepcopy(state))
    fake(operations, "checkpoint", lambda _, name, update: state.update(deepcopy(update)))
    fake(operations, "complete", lambda _, verdict: verdict)
    fake(operations, "usage", {})
    fake(operations, "fail", fail)
    fake(reports.fa, "passport_view", dict(name="tester", env="scope", class_key="topic"))
    fake(reports.memory, "current_situation", {})
    fake(reports.memory, "existing_experience", None)
    fake(reports.memory, "typify", typify)
    fake(reports.memory, "create_artifact", create)
    fake(reports.memory, "artifact_view", lambda aid: cards[aid])
    promote = fake(reports.memory, "maybe_promote", None)
    fake(reports.weights, "recompute_for", None)
    reward = fake(reports.weights, "rep_update", None)
    fake(long_experience, "report_view", lambda obj: obj)
    fake(config, "role_models", SimpleNamespace(judges={}, fast="mock"))
    fake(
        verifier,
        "verify_task",
        {
            "protocol": "addressed-v1",
            "status": "pending",
            "verified": None,
            "borrow_id": "b",
            "learning_applied": True,
            "artifact_assessments": [{"artifact_id": "credited"}],
            "pending_artifact_ids": ["unknown"],
        },
    )
    fake(llm, "call_scope", lambda **kw: nullcontext(Mock(snapshot=Mock(return_value={}))))
    emitted = []

    def vote(role, tier, system, prompt, **kwargs):
        assert worker_context.revision() and "task-23" in prompt
        assert all(row["status"] == config.ST_NEW for row in cards.values())
        relations = []
        if "limit 20" in prompt:
            assert "earlier proposal" in prompt and "limit 10" in prompt
            relations.append(
                {
                    "target_id": "A",
                    "target_version": 1,
                    "relation": "conflict",
                    "scope": [],
                    "evidence": {"candidate_quote": "limit 20", "target_quote": "limit 10", "reason": "same resource"},
                }
            )
        return {"verdict": "принять", "reason": "ok", "relations": relations}

    def publish(card, votes):
        emitted.extend(beacon_relations._panel_relations(card, votes))
        return []

    calls = fake(llm, "ask_role_json", vote)
    fake(beacon_relations, "publish", publish)
    output = json.loads(
        reports._report_work(
            "worker",
            "task-23",
            "did work",
            "success",
            new_experiences=["limit 10", "limit 20"],
            _beacon_binding={"borrow_id": "b"},
        )
    )
    assert output["accepted"] and output["verification"]["practice_credit"]
    assert state["publication_settled"] and calls.call_count == 3 and reward.call_count == 1
    assert [r["artifact_id"] for r in output["admissions"]] == ["A"]
    assert [r["artifact_id"] for r in output["panels"]] == ["B"]
    assert "votes_accept" not in output["admissions"][0] and output["admissions"][0]["panel_called"] is False
    assert output["panels"][0]["votes_accept"] == 3 and output["panels"][0]["panel_called"] is True
    promote.assert_called_once_with("credited")
    assert len(emitted) == 1 and emitted[0][1]["relation"] == "conflict" and len(emitted[0][2]) == 3
    assert {row["origin"] for row in cards.values()} == {"опыт"}
    assert not worker_context.revision()
