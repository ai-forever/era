"""Persistence for lifecycle; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import READ_ONLY_SNAPSHOT_SQL, Row
import json

from .practice_policy import scored_sql
from .records import Records


class LifecycleRecords(Records):
    """Persist the review queue, its evidence, decisions and resulting restrictions."""

    def enqueue(
        self,
        review_id: str,
        kind: str,
        target: str,
        payload_json: str,
        payload_sha: str,
        state: str,
        created: float,
    ) -> None:
        """Add an identified review to the queue once, preserving any earlier decision."""
        self._db.execute(
            "INSERT OR IGNORE INTO lifecycle_reviews (id,kind,target_id,payload_json,payload_sha256,state,created_at) VALUES(?,?,?,?,?,?,?)",
            (review_id, kind, target, payload_json, payload_sha, state, created),
        )

    def derivation_review(self, review_id: str) -> Row | None:
        """Load the source-change review referenced by the lifecycle operation."""
        return self._db.execute("SELECT * FROM derivation_reviews WHERE id=?", (review_id,)).fetchone()

    def trajectory_hash(self, report_id: str) -> Row | None:
        """Look up the recorded digest before accepting a replay of a practice report."""
        return self._db.execute("SELECT payload_sha256 FROM trajectory_records WHERE report_id=?", (report_id,)).fetchone()

    def add_trajectory(
        self,
        report_id: str,
        borrow_id: str,
        artifact_id: str,
        payload_json: str,
        checksum: str,
        created: float,
    ) -> None:
        """Insert a trace of declared versus observed behavior keyed by report."""
        self._db.execute(
            "INSERT OR IGNORE INTO trajectory_records(report_id,borrow_id,artifact_id,payload_json,payload_sha256,created_at) VALUES(?,?,?,?,?,?)",
            (report_id, borrow_id, artifact_id, payload_json, checksum, created),
        )

    def application_report(self, report_id: str) -> Row | None:
        """Read the reported use of one delivered artifact."""
        return self._db.execute("SELECT * FROM application_reports WHERE id=?", (report_id,)).fetchone()

    def verification(self, report_id: str) -> Row | None:
        """Load the independently recorded verdict and associated evidence for the report."""
        return self._db.execute("SELECT * FROM application_verifications WHERE report_id=?", (report_id,)).fetchone()

    def report_permission(self, report_id: str) -> Row | None:
        """Read whether this report may contribute to an evolution decision."""
        return self._db.execute("SELECT learning_allowed FROM application_reports WHERE id=?", (report_id,)).fetchone()

    def practice_evidence(self, artifact: str, version: int, content_sha: str) -> list[Row]:
        """List admitted evidence for the exact artifact version and content digest."""
        return self._db.execute(
            "SELECT * FROM application_reports WHERE artifact_id=? AND artifact_version=? AND "
            "content_sha256=? AND learning_allowed=1 AND verification IN "
            "('verified','contract_admitted') AND result IN ('success','failure') ORDER BY created_at,id",
            (artifact, version, content_sha),
        ).fetchall()

    def derivation_source(self, review_id: str) -> Row | None:
        """Find the source artifact named by a derivation review."""
        return self._db.execute("SELECT source_id FROM derivation_reviews WHERE id=?", (review_id,)).fetchone()

    def awaiting_evidence(self) -> list[Row]:
        """List deferred reviews in creation order to discover newly available evidence."""
        return self._db.execute("SELECT * FROM lifecycle_reviews WHERE state='awaiting_evidence' ORDER BY created_at,id").fetchall()

    def continue_review(self, review_id: str) -> None:
        """Mark a still-deferred review as continued when evidence becomes available."""
        self._db.execute("UPDATE lifecycle_reviews SET state='continued_with_evidence' WHERE id=? AND state='awaiting_evidence'", (review_id,))

    def source_snapshot(self, target: str, source: str) -> Row | None:
        """Read the source version originally captured for a derived artifact."""
        return self._db.execute("SELECT source_json FROM derivation_source_snapshots WHERE derived_id=? AND source_id=?", (target, source)).fetchone()

    def lineage_entry(self, target: str, source: str) -> Row | None:
        """Read one recorded dependency between a derived artifact and its source."""
        return self._db.execute("SELECT * FROM derivation_sources WHERE derived_id=? AND source_id=?", (target, source)).fetchone()

    def lineage(self, target: str) -> list[Row]:
        """List every source attached to the target artifact."""
        return self._db.execute("SELECT * FROM derivation_sources WHERE derived_id=?", (target,)).fetchall()

    def trajectory_record(self, report_id: str) -> Row | None:
        """Read the persisted comparison between expected and observed behavior."""
        return self._db.execute("SELECT * FROM trajectory_records WHERE report_id=?", (report_id,)).fetchone()

    def plans_for_borrow(self, borrow_id: str) -> list[Row]:
        """List the exact delivery revision plans in stable creation order."""
        return self._db.execute("SELECT * FROM trajectory_plans WHERE borrow_id=? ORDER BY created_at,id", (borrow_id,)).fetchall()

    def review(self, review_id: str) -> Row | None:
        """Look up one lifecycle review, including its current state and payload."""
        return self._db.execute("SELECT * FROM lifecycle_reviews WHERE id=?", (review_id,)).fetchone()

    def derivations(self) -> list[Row]:
        """Enumerate recorded derivation edges in deterministic target and source order."""
        return self._db.execute("SELECT * FROM derivation_sources ORDER BY derived_id,source_id").fetchall()

    def previous_source_changes(self, target: str) -> list[Row]:
        """Read earlier change payloads and decisions for the same target."""
        return self._db.execute("SELECT result_json,payload_json FROM lifecycle_reviews WHERE kind='source_change' AND target_id=?", (target,)).fetchall()

    def restrictions(self, artifact_id: str) -> list[Row]:
        """List the current admission restrictions on an artifact."""
        return self._db.execute("SELECT * FROM lifecycle_restrictions WHERE artifact_id=?", (artifact_id,)).fetchall()

    def scored_failure(self, report_id: str) -> Row | None:
        """Check that a report records a failure admitted by the practice scoring policy."""
        return self._db.execute("SELECT 1 FROM application_reports p WHERE p.id=? AND p.result='failure' AND " + scored_sql(), (report_id,)).fetchone()

    def save_restriction(
        self,
        review: str,
        artifact: str,
        scope: str,
        revision: str,
        reason: str,
        timestamp: float,
    ) -> None:
        """Persist the scope restriction and evidence revision imposed by one review."""
        self._db.execute(
            "INSERT INTO lifecycle_restrictions(review_id,artifact_id,scope_json,artifact_revision,reason,created_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(review_id) DO UPDATE SET artifact_id=excluded.artifact_id,scope_json=excluded.scope_json,"
            "artifact_revision=excluded.artifact_revision,reason=excluded.reason,created_at=excluded.created_at",
            (review, artifact, scope, revision, reason, timestamp),
        )

    def finish(self, state: str, result_json: str, operation: str, review: str) -> None:
        """Publish the terminal review state and result with the responsible operation."""
        self._db.execute("UPDATE lifecycle_reviews SET state=?,result_json=?,operation_id=? WHERE id=?", (state, result_json, operation, review))

    def pending_reviews(self) -> list[Row]:
        """List pending review rows in their scheduling order."""
        return self._db.execute("SELECT * FROM lifecycle_reviews WHERE state='pending' ORDER BY created_at,id").fetchall()

    def unresolved_review(self) -> Row | None:
        """Look for work whose dispatch or outcome still needs resolution."""
        return self._db.execute("SELECT 1 FROM lifecycle_reviews WHERE state IN ('reviewing','unknown') LIMIT 1").fetchone()

    def save_scan_cursor(self, value: str) -> None:
        """Persist the last visited queue position to resume bounded scans."""
        self._db.execute("INSERT INTO meta(key,value) VALUES('lifecycle_scan_cursor',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))

    def has_derivation(self, review: str) -> Row | None:
        """Check that the source-change review still exists."""
        return self._db.execute("SELECT 1 FROM derivation_reviews WHERE id=?", (review,)).fetchone()

    def mark_stale(self, reason_json: str, review_id: str) -> None:
        """Mark a pending review obsolete without displacing another stage's claim."""
        self._db.execute("UPDATE lifecycle_reviews SET state='stale',result_json=? WHERE id=? AND state='pending'", (reason_json, review_id))

    def claim_review(self, operation: str, review: str) -> int:
        """Claim one pending review and return the number of rows claimed."""
        return self._db.execute("UPDATE lifecycle_reviews SET state='reviewing',operation_id=? WHERE id=? AND state='pending'", (operation, review)).rowcount

    def set_review_state(self, state: str, result: str, review: str) -> None:
        """Record a deferred decision or release a review for another attempt."""
        self._db.execute("UPDATE lifecycle_reviews SET state=?,result_json=? WHERE id=?", (state, result, review))

    def mark_unknown(self, review_id: str) -> None:
        """Mark an interrupted review for explicit reconciliation."""
        self._db.execute("UPDATE lifecycle_reviews SET state='unknown' WHERE id=?", (review_id,))

    def scan_pending(self, limit: int) -> list[dict]:
        """Read a single snapshot of the pending queue across cursor wraparound."""
        cursor_key = "SELECT value FROM meta WHERE key='lifecycle_scan_cursor'"
        start = "SELECT * FROM lifecycle_reviews WHERE state='pending' AND (created_at,id) "
        outer = not self._db.in_transaction
        with self._db:
            if outer:
                self._db.execute(READ_ONLY_SNAPSHOT_SQL)
            cursor = self._db.execute(cursor_key).fetchone()
            after = json.loads(cursor[0]) if cursor else [-1, ""]
            rows = list(self._db.execute(start + "> (?,?) ORDER BY created_at,id LIMIT ?", (*after, limit)))
            if cursor and len(rows) < limit:
                rows.extend(self._db.execute(start + "<= (?,?) ORDER BY created_at,id LIMIT ?", (*after, limit - len(rows))))
            return [dict(row) for row in rows]

    def restriction_snapshot(self) -> list[dict]:
        """Capture current admission restrictions for lifecycle rollback."""
        return [dict(row) for row in self._db.execute("SELECT * FROM lifecycle_restrictions")]

    def snapshot_restrictions(self) -> dict[str, list[dict]]:
        """Build the lifecycle section of a logical memory snapshot."""
        return {"lifecycle_restrictions": self.restriction_snapshot()}

    def restore_snapshot(self, payload: dict[str, list[dict]]) -> None:
        """Require the exact lifecycle section before replacing its rows."""
        if set(payload) != {"lifecycle_restrictions"}:
            raise ValueError("lifecycle snapshot schema mismatch")
        self.restore_restrictions(payload["lifecycle_restrictions"])

    def restore_restrictions(self, rows: list[dict]) -> None:
        """Validate and replace the saved restriction set within the caller's transaction."""
        columns = [row[1] for row in self._db.execute("PRAGMA table_info(lifecycle_restrictions)")]
        expected = set(columns)
        bindings = []
        for row in rows:
            if set(row) != expected:
                raise ValueError("lifecycle snapshot column mismatch")
            bindings.append(tuple(row[key] for key in columns))
        self._db.execute("DELETE FROM lifecycle_restrictions")
        marks = ",".join("?" for _ in columns)
        self._db.executemany(f"INSERT INTO lifecycle_restrictions({','.join(columns)}) VALUES({marks})", bindings)
