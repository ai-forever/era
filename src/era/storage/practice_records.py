"""Persistence for practice; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from collections.abc import Sequence
from .practice_policy import scored_sql
from .records import Records


class PracticeRecords(Records):
    """Persist application claims, verification decisions and scored practice evidence."""

    def report_digest(self, report: str) -> Row | None:
        """Read the recorded digest before accepting a repeat submission."""
        return self._db.execute("SELECT report_sha256 FROM application_reports WHERE id=?", (report,)).fetchone()

    def add_report(
        self,
        report: str,
        borrow: str,
        artifact: str,
        version: int,
        content_sha: str,
        agent: str,
        protocol: str,
        body: str,
        body_sha: str,
        result: str,
        coverage: float,
        fulfilled: float | None,
        verification: str,
        reason: str,
        allowed: int,
        timestamp: float,
    ) -> None:
        """Insert one immutable application claim and its initial verification state."""
        self._db.execute(
            "INSERT INTO "
            "application_reports(id,borrow_id,artifact_id,artifact_version,content_sha256,agent_id,protocol,report_json,report_sha256,result,coverage,fulfilled_fraction,verification,verify_reason,learning_allowed,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                report,
                borrow,
                artifact,
                version,
                content_sha,
                agent,
                protocol,
                body,
                body_sha,
                result,
                coverage,
                fulfilled,
                verification,
                reason,
                allowed,
                timestamp,
            ),
        )

    def report_summaries(self, borrow: str) -> list[Row]:
        """Read the public report outcomes for the borrow in artifact order."""
        return self._db.execute(
            "SELECT artifact_id,result,coverage,fulfilled_fraction,verification FROM application_reports WHERE borrow_id=? ORDER BY artifact_id", (borrow,)
        ).fetchall()

    def has_artifact_reports(self, artifact: str) -> Row | None:
        """Check whether the artifact has addressed practice history."""
        return self._db.execute("SELECT 1 FROM application_reports WHERE artifact_id=? LIMIT 1", (artifact,)).fetchone()

    def set_outcome(self, zone: str, artifact: str) -> None:
        """Update the artifact's outcome zone after practice is scored."""
        self._db.execute("UPDATE artifacts SET outcome_zone=? WHERE id=?", (zone, artifact))

    def scored_author_reports(self, author: str) -> list[Row]:
        """Return the author's reports that satisfy the active verification rule."""
        return self._db.execute(
            "SELECT p.*,a.author_id,a.class_key FROM application_reports p JOIN artifacts a ON "
            "a.id=p.artifact_id WHERE a.author_id=? AND p.learning_allowed=1 AND " + scored_sql(),
            (author,),
        ).fetchall()

    def borrows_with_claims(self, task: str, protocol: str) -> list[Row]:
        """List closed borrows that still have unverified reports for this task."""
        return self._db.execute(
            "SELECT b.* FROM borrows b WHERE b.task_id=? AND b.practice_protocol=? AND b.closed_at IS "
            "NOT NULL AND EXISTS (SELECT 1 FROM application_reports p WHERE p.borrow_id=b.id AND "
            "p.verification='claimed') ORDER BY b.closed_at,b.id",
            (task, protocol),
        ).fetchall()

    def last_closed_borrow(self, task: str, protocol: str) -> Row | None:
        """Find the latest closed borrow for replay when no reports await verification."""
        return self._db.execute(
            "SELECT id FROM borrows WHERE task_id=? AND practice_protocol=? AND closed_at IS NOT NULL ORDER BY closed_at DESC,id DESC LIMIT 1", (task, protocol)
        ).fetchone()

    def task_learning(self, task: str) -> Row | None:
        """Look up the learning permission on the linked task."""
        return self._db.execute("SELECT learning_allowed FROM tasks WHERE id=?", (task,)).fetchone()

    def claimed_reports(self, borrow: str) -> list[Row]:
        """Return the reports that still require an independent verification decision."""
        return self._db.execute("SELECT * FROM application_reports WHERE borrow_id=? AND verification='claimed'", (borrow,)).fetchall()

    def execution_result(self, logical_key: str) -> Row | None:
        """Read the completed operation result used to verify an execution."""
        return self._db.execute("SELECT result FROM operations WHERE logical_key=? AND state='completed'", (logical_key,)).fetchone()

    def session_evidence(self, logical_key: str) -> Row | None:
        """Read the completed session evidence associated with the expected logical key."""
        return self._db.execute(
            "SELECT result FROM operations WHERE logical_key=? AND state='completed' AND kind='session_evidence'", (logical_key,)
        ).fetchone()

    def learning_permission(self, borrow: str, task: str) -> Row | None:
        """Read the intersection of borrow and task permissions in one snapshot."""
        return self._db.execute(
            # LEAST of the two 0/1 flags is the same truth table as a boolean
            # AND, and (unlike AND) works directly on Postgres's integer columns.
            "SELECT LEAST(b.learning_allowed, t.learning_allowed) FROM borrows b JOIN tasks t ON t.id=b.task_id WHERE b.id=? AND t.id=?",
            (borrow, task),
        ).fetchone()

    def apply_verdict(self, status: str, reason: str, allowed: int, report: str) -> int:
        """Update a still-claimed report once and narrow its learning permission."""
        return self._db.execute(
            "UPDATE application_reports SET verification=?,verify_reason=?, learning_allowed=LEAST(learning_allowed, CAST(? AS integer)) WHERE id=? AND verification='claimed'",
            (status, reason, allowed, report),
        ).rowcount

    def report_learning(self, report: str) -> Row | None:
        """Read the persisted learning permission following a verdict."""
        return self._db.execute("SELECT learning_allowed FROM application_reports WHERE id=?", (report,)).fetchone()

    def verified_successes(self, borrow: str) -> list[Row]:
        """List distinct materials with verified, learning-eligible successes in this borrow."""
        return self._db.execute(
            "SELECT DISTINCT artifact_id FROM application_reports WHERE borrow_id=? AND verification='verified' AND result='success' AND learning_allowed=1",
            (borrow,),
        ).fetchall()

    def borrower_counts(self, ids: Sequence[str], *, addressed: bool) -> dict[str, tuple[int, int]]:
        """Count distinct verified borrowers per card; mixed results count as failure."""
        if not ids:
            return {}
        if addressed:
            table, failure = "application_reports", "failure"
            verified = "p.learning_allowed=1 AND " + scored_sql()
        else:
            table, failure = "applications", "неудача"
            verified = "p.verified=1 AND p.result IN ('успех','неудача')"
        marks = ",".join("?" for _ in ids)
        rows = self._db.execute(
            f"SELECT artifact_id, COUNT(*) - SUM(failed), SUM(failed) FROM ("
            f"SELECT p.artifact_id, p.agent_id, MAX(CASE WHEN p.result=? THEN 1 ELSE 0 END) failed "
            f"FROM {table} AS p WHERE p.artifact_id IN ({marks}) AND {verified} "
            "GROUP BY p.artifact_id,p.agent_id) GROUP BY artifact_id",
            (failure, *ids),
        )
        return {aid: (ok, failed) for aid, ok, failed in rows}
