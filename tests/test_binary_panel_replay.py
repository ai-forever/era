"""Binary publication votes and addressed assessment, including receipt replay across modes."""

from contextlib import nullcontext
from itertools import product
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from era.core.decision_policy import decision_mode
from era.experience import borrows, judges, operations, policy, practice_verify, verifier
from era.foundation import config
from era.foundation.runtime_io import canonical
from era.models import llm
from era.storage import database as db, panel_integrity
from tests.test_fact_trust_calibration import _card
from tests.test_addressed_publication import _row


@pytest.fixture
def owner(monkeypatch):
    draft = dict(_card("A", status=config.ST_NEW), supersedes=None)
    store = Mock()
    store.artifact.return_value = draft
    store.lock_panel.return_value = {"A": draft}
    store.task.return_value = None
    store.verdict_pair.return_value = []
    store.has_judgments.return_value = False
    store.prior_publications.return_value = 0
    monkeypatch.setattr(db, "now", lambda: 12)
    monkeypatch.setattr(db, "judge_records", lambda: store)
    monkeypatch.setattr(db, "memory_rows", lambda: SimpleNamespace(other_active_artifacts=lambda _: []))
    monkeypatch.setattr(db, "beacon_relations_records", lambda: Mock())
    monkeypatch.setattr(db, "atomic", lambda: nullcontext(Mock()))
    monkeypatch.setattr(config, "role_models", lambda: SimpleNamespace(judges={}, fast="local_test", verifier="local_test"))
    ledger = {}
    monkeypatch.setattr(db, "log", lambda event, key, data: ledger.update({event: data}))
    return draft, store, ledger


@pytest.mark.parametrize("mode", ["soft", "strict"])
@pytest.mark.parametrize("ballot", list(product(("принять", "отклонить"), repeat=3)))
def test_binary_policy_is_pinned_through_publication_and_replay(owner, monkeypatch, mode, ballot):
    draft, store, ledger = owner
    calls = Mock(side_effect=[dict(verdict=v, reason="checked the source") for v in ballot])
    monkeypatch.setattr(llm, "ask_role_json", calls)
    yes = ballot.count("принять")
    target = config.ST_VERIFIED if yes >= 2 else config.ST_MINORITY if yes == 1 and mode == "soft" else config.ST_REJECTED
    with decision_mode(mode):
        votes = judges.prepare_comparison(draft, "journal")
        assert judges.projected_status(votes) == target
        assert judges.comparison_valid(draft, votes, "journal")
        panel = judges.apply_panel("A", votes, reward_author=False)
    assert panel["status"] == target and panel["votes_accept"] == yes
    event = ledger["панель.вердикт"]
    tag = "strict" if mode == "strict" else None
    assert event.get("decision_mode") == tag
    assert all(v.get("decision_mode") == tag for v in votes)
    fact = ledger["факт.основания"]
    if mode == "strict":
        assert fact["decision"] == ("accepted" if yes >= 2 else "rejected")
        assert fact["state"] != "unknown"
    elif yes == 0:
        assert fact["state"] == "unknown"
    rows = sorted((v["judge"], v["verdict"], v["model"], v["reason"]) for v in votes)
    assert panel_integrity._verdict("A", 1, target, event, rows, {}) == ""
    if yes == 1:
        other = config.ST_REJECTED if mode == "soft" else config.ST_MINORITY
        assert panel_integrity._verdict("A", 1, other, {**event, "статус": other}, rows, {}) == "outcome"
    store.verdict_pair.return_value = [{"detail": json.dumps(event)}]
    store.recorded_votes.return_value = [dict(zip(("judge", "verdict", "model", "reason"), row, strict=True)) for row in rows]
    with decision_mode("soft" if mode == "strict" else "strict"):
        assert not judges.comparison_valid(draft, votes, "journal")
        replay = judges.apply_panel("A", votes, reward_author=False)
    assert replay["replayed"] and replay["status"] == target
    assert calls.call_count == 3 and store.record_vote.call_count == 3
    store.set_status.assert_called_once_with(target, "A")


@pytest.mark.parametrize(
    "answer",
    [
        {},
        None,
        {"verdict": "unknown", "reason": "unclear"},
        {"verdict": "принять", "reason": " "},
        {"verdict": "принять", "reason": "unsupported", "reason_code": "missing_evidence"},
        llm.LLMError("unavailable"),
    ],
)
def test_bad_or_unavailable_vote_is_not_a_rejection(owner, monkeypatch, answer):
    draft, store, ledger = owner
    ask = Mock(side_effect=[answer])
    monkeypatch.setattr(llm, "ask_role_json", ask)
    with decision_mode("strict"), pytest.raises(llm.LLMError):
        judges.prepare_comparison(draft, "journal")
    assert not ledger and not store.record_vote.called and not store.set_status.called
    assert ask.call_count == 1 and ask.call_args.kwargs["repair_json"] is False


@pytest.mark.parametrize("response", ["verified", "rejected", "unknown", "inconsistent", "missing", "broken", "transport"])
def test_addressed_practice_distinguishes_a_denial_from_transport_or_format_failure(owner, monkeypatch, response):
    store = Mock()
    store.claimed_reports.return_value = [_row(1)]
    store.execution_result.return_value = {"result": canonical({"journal": ["2" if response == "missing" else "1"]})}
    store.session_evidence.return_value = None
    store.learning_permission.return_value = (1,)
    store.report_learning.return_value = (0,)
    store.apply_verdict.return_value = 1
    monkeypatch.setattr(borrows, "application_delivery", lambda _: dict(artifacts=[dict(id="A")]))
    monkeypatch.setattr(operations, "held_out", lambda: False)
    monkeypatch.setattr(llm, "current_scope", lambda: SimpleNamespace(budget=SimpleNamespace(attempts=[]), operation_id="ops"))
    monkeypatch.setattr(verifier, "journal_limit", lambda: 8000)
    monkeypatch.setattr(practice_verify, "_refresh", Mock())
    audit = Mock()
    monkeypatch.setattr(policy, "receipt", audit)
    vote = dict(
        artifact_id="A",
        verdict="verified" if response == "inconsistent" else response,
        reason="reviewed",
        applicability_confirmed=True,
        use_confirmed=response != "inconsistent",
        causal_material_fault=False,
    )
    answer = llm.LLMError("unavailable") if response == "transport" else {} if response == "broken" else dict(assessments=[vote])
    ask = Mock(side_effect=[answer])
    monkeypatch.setattr(llm, "ask_role_json", ask)
    with decision_mode("strict"):
        result = practice_verify._verify_borrow(store, dict(id="borrow", learning_allowed=True), "task", "done", False, None)
    (entry,) = result["local_assessments"]
    if response in ("unknown", "broken", "transport"):
        assert "verdict" not in entry and result["status"] == "pending"
        assert not store.apply_verdict.called and audit.call_args.kwargs["verdict"] == "unscored"
    else:
        expected = "verified" if response == "verified" else "rejected"
        assert entry["verdict"] == entry["status"] == expected == audit.call_args.kwargs["verdict"]
        assert entry["verified"] == (expected == "verified") and result["status"] == "completed"
        assert store.apply_verdict.call_args.args[0] == expected
    if response == "missing":
        assert not ask.called and audit.call_args.kwargs["verifier"] == "evidence-resolver-v1"
    else:
        assert "unknown" not in ask.call_args.args[2] and ask.call_count == 1
    assert not result["learning_applied"]


def test_soft_verifier_still_accepts_abstention():
    vote = dict(artifact_id="A", verdict="unknown", reason="insufficient", applicability_confirmed=False, use_confirmed=False, causal_material_fault=False)
    with decision_mode("soft"):
        assert practice_verify._assessment_verdicts(dict(assessments=[vote]), {"A"}) == {"A": vote}
    with decision_mode("strict"), pytest.raises(ValueError):
        practice_verify._assessment_verdicts(dict(assessments=[vote]), {"A"})


@pytest.mark.parametrize("bad", [[], [{"judge": "strict", "verdict": "принять"}] * 3, [{"verdict": "unknown"}] * 3])
def test_incomplete_or_duplicate_panels_never_publish(bad):
    with decision_mode("strict"), pytest.raises(ValueError):
        judges.projected_status(bad)


@pytest.mark.parametrize(
    "reply,want",
    [
        (dict(verified=True, reason="checked"), True),
        (dict(verified=False, reason="missing support"), False),
        (dict(verified=True, reason=""), None),
        (dict(verified=True, reason="reviewed", verdict="unknown"), None),
        (dict(verified="unknown", reason="unsupported"), None),
        (dict(verified=1, reason="coercion"), None),
        (llm.LLMError("transport"), None),
    ],
)
def test_outcome_failures_never_update_success_or_reputation(owner, monkeypatch, reply, want):
    _, _, ledger = owner
    store = Mock()
    store.addressed_borrow.return_value = None
    store.task.return_value = dict(text="Summarize", done_criteria="One paragraph", env="local", learning_allowed=1)
    store.pending_successes.return_value = [dict(id="borrow", applied_ids="[]", learning_allowed=1)]
    store.execution_result.return_value = {"result": canonical({"journal": "consulted the note", "output_manifest": []})}
    store.latest_state.return_value = {"verified": None, "learning_allowed": 1}
    store.pending_permission.return_value = (1,)
    monkeypatch.setattr(db, "verifier_records", lambda: store)
    monkeypatch.setattr(verifier, "ensure_verifier", lambda env: "service")
    monkeypatch.setattr(verifier, "journal_limit", lambda: 1000)
    monkeypatch.setattr(verifier, "_file_claim_audit", lambda *a: {"violations": []})
    monkeypatch.setattr(verifier, "_applied_artifact_evidence", lambda *a: [])
    ask = Mock(side_effect=[reply])
    monkeypatch.setattr(llm, "ask_role_json", ask)
    with decision_mode("strict"):
        outcome = verifier.verify_task("task", "the summary", learn=False)
    assert ask.call_count == 1 and ask.call_args.kwargs["repair_json"] is False
    assert outcome["verified"] is want and not outcome["learning_applied"]
    if want is None:
        assert outcome["status"] == "pending" and "исход.проверка" not in ledger
        assert not store.set_verdict.called
    else:
        assert store.set_verdict.call_args.args[0] == int(want)
        assert "исход.проверка" in ledger


def test_missing_publication_artifact_has_an_explicit_error(monkeypatch):
    store = Mock()
    store.artifact.return_value = None
    monkeypatch.setattr(db, "judge_records", lambda: store)
    with pytest.raises(ValueError, match="panel_candidate_unavailable"):
        judges.apply_publication_group(["missing"])
