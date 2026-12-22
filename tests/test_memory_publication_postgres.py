"""Acceptance through PostgreSQL and actual proposal, publication and read paths."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading
from unittest.mock import patch
import pytest
from era.foundation import config
from era.core.card_contract import create_reviewed_version, RELEVANCE_POLICY
from era.retrieval.query_selection import select_query
from era.storage import database as db
from era.storage.panel_integrity import panel_discrepancies
from era.experience import judges, memory, weights, memory_mutations, mutation_ops, beacon_slice, condense_stage, lifecycle, operations, provenance
from . import test_postgres_storage

cluster = test_postgres_storage.cluster


def _contract(goal="ship", pre=None):
    return dict(
        schema="beacon-v1",
        address=dict(goal=goal, relation="dispatch", constraints=[]),
        pre=pre or [],
        post=[dict(id="sent", fact="delivered", op="eq", value=True)],
        dependencies=[],
        coverage=[],
    )


def _card(name, *, contract=None, status=config.ST_NEW, topic="topic"):
    db.ensure_author(name, name, "agent")
    return memory.create_artifact(
        "skill", topic + ".dispatch", "env", "Review " + name, "Verify the dispatch note for " + name, "", name, status, beacon=contract
    )


def _votes(aid, relations=None):
    with patch.object(judges.llm, "ask_role_json", return_value=dict(verdict="принять", reason="ok", relations=relations or [])):
        return judges.prepare_panel(aid, fail_closed=True)


def _visible(goal="ship", **facts):
    return {entry["id"] for entry in beacon_slice.slice_for("topic.dispatch", situation=dict(goal=goal, relation="dispatch", facts=facts), budget=20)}


def test_concurrent_panels_and_receipts(cluster):
    def submit(votes):
        try:
            sync.wait(timeout=10)
            try:
                return "replayed" if judges.apply_panel(aid, votes).get("replayed") else "applied"
            except ValueError as exc:
                assert "replay_conflict" in str(exc)
                return "conflict"
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(32):
            author = f"panel{i}"
            aid = _card(author, contract=_contract(str(i)) if i & 2 else None, topic=author)
            votes = _votes(aid)
            changed = [dict(v, reason="another") for v in votes] if i & 1 else votes
            sync = threading.Barrier(2)
            pair = [votes, changed] if i & 4 else [changed, votes]
            assert set(pool.map(submit, pair)) == {"applied", "conflict" if i & 1 else "replayed"}
            assert len(db.judge_records().recorded_votes(aid)) == 3
            (event,) = db.judge_records().verdict_pair(aid)
            actual = json.loads(event["detail"])["вердикты"]
            assert judges.apply_panel(aid, actual)["replayed"]
            assert weights.rep_get(author, author) == pytest.approx(0.03, abs=1e-5)


def test_conflicting_old_votes_do_not_become_a_successful_replay(cluster):
    aid = _card("review")
    votes = _votes(aid)
    assert judges.apply_panel(aid, votes)["status"] == config.ST_VERIFIED
    cluster.execute("UPDATE judgments SET reason='different' WHERE artifact_id=? AND judge='strict'", (aid,))
    for _ in range(2):
        assert aid in panel_discrepancies(cluster.execute)
        with pytest.raises(ValueError, match="inconsistent"):
            judges.apply_panel(aid, votes)
    cluster.execute("UPDATE judgments SET reason='ok' WHERE artifact_id=? AND judge='strict'", (aid,))
    assert not panel_discrepancies(cluster.execute)
    assert judges.apply_panel(aid, votes)["replayed"]
    assert weights.rep_get("review", "topic") == pytest.approx(0.03, abs=1e-5)


def test_target_withdrawal_invalidates_relation_even_after_release(cluster):
    target = _card("target", contract=_contract(), status=config.ST_VERIFIED)
    aid = _card("subject", contract=_contract())
    proposal = dict(
        target_id=target,
        target_version=1,
        relation="alternative",
        scope=[],
        evidence=dict(candidate_quote="note for subject", target_quote="note for target", reason="different path"),
    )
    votes = _votes(aid, [proposal])
    assert all(v["relations"] for v in votes)
    assert memory_mutations.revoke(target, "owner")["revoked"]
    with pytest.raises(ValueError, match="no_longer_eligible"):
        judges.apply_panel(aid, votes)
    assert all(target not in v["reviewed_ids"] for v in _votes(aid))
    cluster.execute("UPDATE artifacts SET status=?,retired=0 WHERE id=?", (config.ST_VERIFIED, target))
    with pytest.raises(ValueError, match="stale"):
        judges.apply_panel(aid, votes)
    assert not db.judge_records().recorded_votes(aid)
    assert len(judges.apply_panel(aid, _votes(aid, [proposal]))["relations"]) == 1


@pytest.mark.parametrize("addressed", [True, False])
def test_quarantine_cannot_be_undone_by_an_old_ballot(cluster, addressed):
    aid = _card("quarantined", contract=_contract() if addressed else None)
    votes = _votes(aid)
    mutation_ops.quarantine_artifact(aid)
    with pytest.raises(ValueError, match="ineligible"):
        judges.apply_panel(aid, votes)
    with patch.object(judges.llm, "ask_role_json") as model, pytest.raises(ValueError, match="ineligible"):
        judges.prepare_panel(aid, fail_closed=True)
    model.assert_not_called()
    assert aid not in _visible()
    cluster.execute("UPDATE artifacts SET status=?,retired=0 WHERE id=?", (config.ST_NEW, aid))
    with pytest.raises(ValueError, match="stale"):
        judges.apply_panel(aid, votes)
    assert weights.rep_get("quarantined", "topic") == 0.0
    assert judges.apply_panel(aid, _votes(aid))["status"] == config.ST_VERIFIED
    db.close()
    assert weights.rep_get("quarantined", "topic") == pytest.approx(0.03, abs=1e-5)
    if addressed:
        assert aid in _visible()


def test_expiry_between_preparation_and_publication(cluster):
    aid = _card("expires")
    expires = db.now() + 60
    cluster.execute("UPDATE artifacts SET valid_until=? WHERE id=?", (expires, aid))
    votes = _votes(aid)
    with patch.object(db, "now", return_value=expires), pytest.raises(ValueError, match="ineligible"):
        judges.apply_panel(aid, votes)
    assert not db.judge_records().recorded_votes(aid)


def test_withdrawal_after_review_preserves_state_and_penalty(cluster):
    for i in range(176):
        author = "owner" + str(i)
        aid = _card(author, contract=_contract("ship" + str(i)) if i % 2 else None, topic=author)
        votes = _votes(aid)
        if i < 80:
            cluster.execute("UPDATE artifacts SET retired=1 WHERE id=?", (aid,))
        elif i < 160:
            cluster.execute("UPDATE artifacts SET status=? WHERE id=?", (config.ST_QUARANTINE, aid))
        else:
            weights.rep_update(author, author, 0.8)
            assert memory_mutations.revoke(aid, "owner")["revoked"]
        with pytest.raises(ValueError, match="ineligible"):
            judges.apply_panel(aid, votes)
        assert not db.judge_records().verdict_pair(aid)
        assert not db.judge_records().recorded_votes(aid)
        if i >= 160:
            db.close()
            cluster = db.connect()
            assert memory_mutations.revoke(aid, "again")["already_revoked"]
            assert weights.rep_get(author, author) == pytest.approx(0.65, abs=1e-5)
        else:
            assert weights.rep_get(author, author) == 0.0
    assert cluster.execute("SELECT COUNT(*) FROM events WHERE kind='артефакт.отозван'").fetchone()[0] == 16
    assert not _visible("ship175")


def test_free_text_prerequisite_needs_a_checked_predicate(cluster, tmp_path):
    address = {"goal": "report", "relation": "dispatch", "constraints": []}
    card = dict(
        id="dispatch",
        version=1,
        title="Dispatch",
        body="Ship the report",
        preconditions="Only in the North",
        accepted=True,
        status="accepted",
        dependencies=[],
        beacon={"address": address},
    )
    options = dict(
        reviewer="owner",
        rationale="Dispatch report only in approved region.",
        relevance=dict(policy=RELEVANCE_POLICY, anchors=["report"], coverage_terms={"intent": ["ship the report"]}),
    )
    post = dict(id="sent", category="postcondition", fact="sent", op="eq", value=True, check="Verify delivery")
    for conditions in ([], [post]):
        with pytest.raises(ValueError, match="formalized"):
            create_reviewed_version(card, conditions=conditions, **options)
    gate = dict(id="region", category="dynamic_state", fact="region", op="eq", value="North", check="Check region")
    approved = create_reviewed_version(card, conditions=[gate, post], **options)
    assert select_query([approved], "Ship the report", address=address, facts={"region": "North"})["status"] == "ready"
    assert select_query([approved], "Ship the report", address=address, facts={"region": "South"})["status"] == "abstain"
    assert select_query([approved], "Ship the report", address=address, facts={})["status"] != "ready"
    import time
    from era.hosts.query_backends import JournalOnlyBackend
    from era.hosts.query_service import QueryService, OBSERVATION_BINDINGS_FILE
    from era.hosts.host_signing import sign_host_event, provision_host_key

    service = QueryService(tmp_path, "region", JournalOnlyBackend())
    try:
        service.activate("session", "project", tmp_path, "client", "build", [], learning=False)
        service.open_task_v2("session", "ship", "Ship the report", time.time() + 60)
        key = provision_host_key(service.root)
        for name, value in (("north", "North"), ("south", "South"), ("empty", None)):
            binding = dict(kind="setup", ttl_seconds=60, environment_revision=name, source_sha256="a" * 64, facts={} if value is None else {"region": value})
            (service.root / OBSERVATION_BINDINGS_FILE).write_text(json.dumps({name: binding}), encoding="utf-8")
            body = dict(
                namespace=service.namespace,
                session_id="session",
                task_key="ship",
                event_id=name,
                observation=dict(
                    event="setup_context_v2",
                    expected_context_revision=service.context_v2("session", "ship")["context_revision"],
                    binding_id=name,
                    observed_at=time.time(),
                ),
            )
            service.accept_host_event(sign_host_event(key, body))
            context = service.context_v2("session", "ship")
            assert context["facts"] == binding["facts"]
            result = select_query([approved], "Ship the report", address=address, facts=context["facts"])
            if value is None:
                assert result["status"] != "ready"
            else:
                assert result["status"] == ("ready" if value == "North" else "abstain")
    finally:
        service.close()


def test_condensation_keeps_type_sensitive_obligations_in_the_delivered_skill(cluster):
    def respond(role, _tier, _system, user, **kwargs):
        if role == "judge":
            return dict(verdict="принять", reason="ok", relations=[])
        assert role == "condense"
        return dict(title="Dispatch", body="Check both dispatch notes", obligations=json.loads(user)["obligations"])

    samples = [(True, 1), (False, 0), (1, 1.0), (0, 0.0), ("1", 1), ("true", True), ("0", False), (1, 1), (True, True)]
    for i, (left, right) in enumerate(samples):
        for j, values in enumerate([(left, right), (right, left)]):
            goal = f"ship{i}order{j}"
            sources = []
            for n, value in enumerate(values):
                gate = dict(id="gate", fact="code", op="in", value=[value, 2])
                aid = _card(goal + str(n), contract=_contract(goal, [gate]), status=config.ST_VERIFIED, topic=goal)
                sources.append(memory.artifact_view(aid))
            oid, admitted, _ = operations.begin("condensation_stage", goal, {"stage_id": goal})
            assert admitted
            with patch.object(condense_stage.llm, "ask_role_json", side_effect=respond):
                ready, reason = condense_stage._stage_prepare({"artifacts": sources}, oid)
            assert ready, reason
            aid = ready["artifact_id"]
            with db.atomic():
                provenance.attach(aid, sources, obligations=ready["mapping"])
                judges.apply_panel(aid, ready["panel"], reward_author=False)
            saved = json.loads(memory.artifact_view(aid)["beacon_json"])
            assert len(saved["pre"]) == (1 if i >= 7 else 2)
            assert len(saved["post"]) == 2 and provenance.is_usable(aid)["usable"]
            assert {aid, *[s["id"] for s in sources]} <= _visible(goal, code=2)
            assert aid not in _visible(goal, code=3)
            assert (aid in _visible(goal, code=left)) == (i >= 7)


def test_empty_review_queue_remains_reusable_after_either_stage(cluster):
    for i in range(4):
        if i == 2:
            _card("catalog", contract=_contract(), status=config.ST_VERIFIED)
        stages = (lifecycle, condense_stage)
        for stage in stages[::-1] if i % 2 else stages:
            key = f"stage{i}"
            assert lifecycle.pending_reviews() == []
            with db.atomic():
                assert lifecycle.pending_reviews() == []
            with patch.object(judges.llm, "ask_role_json") as model:
                first = stage.run_stage(key)
                db.close()
                assert first == stage.run_stage(key)
                assert first.get("operation_state") not in {"unknown", "failed"}, first
            model.assert_not_called()


def test_queue_read_failure_does_not_authorize_reexecution(cluster):
    import psycopg
    from era.storage.lifecycle_records import LifecycleRecords
    from era.foundation.failure_codes import error_detail

    failure = psycopg.errors.NoActiveSqlTransaction("SAVEPOINT can only be used in transaction blocks")
    reviews = db.lifecycle_records()
    reviews.enqueue("queued", "source_change", "missing", '{"review_id":"old"}', "sha", "pending", 1)
    assert [row["id"] for row in reviews.scan_pending(1)] == ["queued"]
    with db.atomic():
        reviews.save_scan_cursor('[1,"queued"]')
        assert [row["id"] for row in reviews.scan_pending(1)] == ["queued"]
        reviews.mark_stale("{}", "queued")
        assert reviews.scan_pending(10) == []
    assert reviews.scan_pending(10) == []
    with patch.object(judges.llm, "ask_role_json") as model:
        with patch.object(LifecycleRecords, "scan_pending", side_effect=failure):
            result = lifecycle.run_stage("today")
            assert result["operation_state"] == "failed", result
        assert not db.owner_profile().requires_review()
        old = "lifecycle_stage:old"
        payload = {"stage_id": "old", "policy": lifecycle._policy(None)}
        operations.begin("lifecycle_stage", old, payload)
        operations.fail(old, "unknown", type(failure).__name__, error_detail(failure))
        db.close()
        assert not db.owner_profile().requires_review()
        assert lifecycle.run_stage("old")["operation_state"] == "unknown"
        assert condense_stage.run_stage("next")["operation_state"] == "completed"
        assert lifecycle.run_stage("after")["operation_state"] == "completed"
        model.assert_not_called()
        db.connect().execute("INSERT INTO llm_attempts(id,call_id,attempt,operation_id,model,started_at) VALUES('call','call',1,?,'model',1)", (old,))
        assert db.owner_profile().requires_review()


def test_live_proposal_cannot_be_stolen_by_a_competing_review(cluster):
    from era.experience import artifact_versions

    aid = _card("existing", status=config.ST_VERIFIED)
    entered, finish = threading.Event(), threading.Event()

    def vote(*args, **kwargs):
        entered.set()
        assert finish.wait(timeout=15)
        return dict(verdict="принять", reason="ok", relations=[])

    def publish(body):
        try:
            return artifact_versions.propose(aid, body, "owner", reason="new dispatch rule", operation_id="revise")
        finally:
            db.close()

    with patch.object(judges.llm, "ask_role_json", side_effect=vote) as model, ThreadPoolExecutor(1) as pool:
        running = pool.submit(publish, "first")
        try:
            assert entered.wait(timeout=15)
            assert publish("first")["operation_state"] == "pending"
            assert publish("second")["error"] == "operation_payload_conflict"
        finally:
            finish.set()
        result = running.result()
        assert result["operation_state"] == "completed"
        assert publish("first") == result
        assert model.call_count == 3
        assert len(db.judge_records().verdict_pair(result["candidate_id"])) == 1
        assert len(db.judge_records().recorded_votes(result["candidate_id"])) == 3
