"""SQL that was written for SQLite must also run on Postgres.

These tests build a throwaway schema with the real migrations. They are skipped unless the `ERA_PG_*` variables
(HOST, USER, PASSWORD, DBNAME and optionally SSLMODE) point to a disposable Postgres database.
"""

from __future__ import annotations

import os
import uuid

import pytest

pytest.importorskip("psycopg")

REQUIRED = ("ERA_PG_HOST", "ERA_PG_USER", "ERA_PG_PASSWORD", "ERA_PG_DBNAME")

pytestmark = pytest.mark.skipif(not all(os.environ.get(name) for name in REQUIRED), reason="ERA_PG_* is not configured")


@pytest.fixture
def conn():
    from era.storage import database, pg

    schema = "era_sqltest_" + uuid.uuid4().hex[:12]
    raw = pg.checkout()
    try:
        database._ensure_migrated(raw, schema)
        yield pg.PgConnection(raw, schema=schema)
    finally:
        raw.execute("RESET search_path")
        raw.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        pg.release(raw)


def test_reputation_event_counter_increments(conn) -> None:
    from era.storage.weight_records import WeightRecords

    store = WeightRecords(conn)
    store.update_reputation("author", "topic", 0.4, 1.0)
    store.update_reputation("author", "topic", 0.6, 2.0)
    assert tuple(conn.execute("SELECT n_events, score FROM reputation WHERE author_id=?", ("author",)).fetchone()) == (2, 0.6)


def test_application_counters_increment(conn) -> None:
    from era.storage.weight_records import WeightRecords

    store = WeightRecords(conn)
    store.record_application("art", True)
    store.record_application("art", True)
    store.record_application("art", False)
    assert tuple(conn.execute("SELECT n_ok, n_fail FROM weights WHERE artifact_id=?", ("art",)).fetchone()) == (2, 1)


def _task(conn, key: str = "t1") -> None:
    conn.execute("INSERT INTO tasks(id,text,env,class_key,created_at,learning_allowed) VALUES(?,?,?,?,?,1)", (key, "text", "env", "class", 1.0))


def test_closing_a_borrow_can_only_narrow_task_learning(conn) -> None:
    from era.storage.borrow_records import BorrowRecords

    _task(conn)
    store = BorrowRecords(conn)
    store.restrict_task_learning(0, "t1")
    store.restrict_task_learning(1, "t1")
    assert conn.execute("SELECT learning_allowed FROM tasks WHERE id=?", ("t1",)).fetchone()[0] == 0


@pytest.mark.parametrize("allowed,expected", [(1, 1), (0, 0), (True, 1), (False, 0)])
def test_verdict_narrows_report_learning(conn, allowed, expected) -> None:
    from era.storage.practice_records import PracticeRecords

    conn.execute(
        "INSERT INTO application_reports(id,borrow_id,artifact_id,artifact_version,content_sha256,agent_id,protocol,report_json,report_sha256,"
        "result,coverage,verification,learning_allowed,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
        ("rep", "b", "a", 1, "h", "ag", "addressed-v1", "{}", "h", "success", 1.0, "claimed", 1.0),
    )
    assert PracticeRecords(conn).apply_verdict("verified", "ok", allowed, "rep") == 1
    assert conn.execute("SELECT learning_allowed FROM application_reports WHERE id=?", ("rep",)).fetchone()[0] == expected
    assert PracticeRecords(conn).apply_verdict("verified", "again", 1, "rep") == 0


def test_weight_snapshot_works_with_and_without_a_transaction(conn) -> None:
    from era.storage.weight_records import WeightRecords

    store = WeightRecords(conn)
    with store.snapshot():
        assert conn.in_transaction
    assert not conn.in_transaction
    conn.execute("BEGIN")
    with store.snapshot():
        store.record_application("art", True)
    assert conn.in_transaction
    conn.execute("COMMIT")
    assert tuple(conn.execute("SELECT n_ok FROM weights WHERE artifact_id=?", ("art",)).fetchone()) == (1,)


class TestSetAsideReport:
    """A report that failed before any effect can be isolated; any trace of an effect blocks it."""

    OID = "autonomy-publish:op1"
    TASK = {
        "task_id": "t1",
        "agent_id": "a1",
        "borrow_id": "b1",
        "report": {"journal": "j", "result": "r", "experience_candidates": ["x"], "application_reports": []},
    }

    def _borrow(self, conn, closed: bool = False) -> None:
        conn.execute(
            "INSERT INTO borrows(id,agent_id,task_id,artifact_ids,budget,opened_at,expires_at,closed_at,practice_protocol) VALUES(?,?,?,?,?,?,?,?,?)",
            ("b1", "a1", "t1", "[]", 6, 1.0, 2.0, 3.0 if closed else None, "addressed-v1"),
        )

    def _proof(self, conn):
        from era.hosts.publication_hold import _unstarted_report_proof

        return _unstarted_report_proof(conn, self.OID, self.TASK, "sess", "hash")

    def test_clean_failure_is_recognised(self, conn) -> None:
        self._borrow(conn)
        proof = self._proof(conn)
        assert proof["disposition"] == "failed_before_any_effect" and proof["publication_calls"] == 0 and proof["retryable"] is False

    @pytest.mark.parametrize("trace", ["operation", "pending", "attempt", "unfinished_attempt", "report", "closed_borrow", "other_open_borrow"])
    def test_any_trace_of_an_effect_blocks_it(self, conn, trace) -> None:
        self._borrow(conn, closed=trace == "closed_borrow")
        now = 1.0
        if trace == "operation":
            conn.execute(
                "INSERT INTO operations(id,kind,logical_key,payload_hash,payload,state,owner,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (self.OID, "report", "report:t1", "h", "{}", "failed", "o", now, now),
            )
        elif trace == "pending":
            conn.execute(
                "INSERT INTO operations(id,kind,logical_key,payload_hash,payload,state,owner,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                ("other", "report", "report:other", "h", "{}", "pending", "o", now, now),
            )
        elif trace in ("attempt", "unfinished_attempt"):
            conn.execute(
                "INSERT INTO llm_attempts(id,call_id,attempt,operation_id,model,started_at,finished_at) VALUES(?,?,?,?,?,?,?)",
                ("at1", "c1", 1, self.OID if trace == "attempt" else "other", "m", now, now if trace == "attempt" else None),
            )
        elif trace == "report":
            conn.execute(
                "INSERT INTO application_reports(id,borrow_id,artifact_id,artifact_version,content_sha256,agent_id,protocol,report_json,report_sha256,"
                "result,coverage,verification,learning_allowed,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
                ("rep", "b1", "a", 1, "h", "a1", "addressed-v1", "{}", "h", "success", 1.0, "claimed", now),
            )
        elif trace == "other_open_borrow":
            conn.execute(
                "INSERT INTO borrows(id,agent_id,task_id,artifact_ids,budget,opened_at,expires_at,practice_protocol) VALUES('b2','a1','t2','[]',6,1.0,2.0,'addressed-v1')"
            )
        with pytest.raises(ValueError, match="publication_hold_evidence_incomplete"):
            self._proof(conn)
