"""Persistence for mutation_ops; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from .records import Records


class MutationOpRecords(Records):
    def attempt_evidence(self, attempt: str) -> list[Row]:
        """Read the attempt and at most two transport receipts in one snapshot to detect ambiguity."""
        return self._db.execute(
            "SELECT a.finished_at,a.status,e.detail FROM llm_attempts a LEFT JOIN events e ON e.kind='llm.transport_meta' AND e.ref=a.id WHERE a.id=? LIMIT 2",
            (attempt,),
        ).fetchall()

    def operation_attempts(self, operation_id: str) -> list[Row]:
        """List the registered physical calls attributable to this mutation."""
        return self._db.execute("SELECT id FROM llm_attempts WHERE operation_id=?", (operation_id,)).fetchall()

    def candidate_status(self, artifact: str) -> Row | None:
        """Inspect the current state before quarantining an aborted candidate."""
        return self._db.execute("SELECT status FROM artifacts WHERE id=?", (artifact,)).fetchone()

    def has_verdict(self, artifact: str) -> Row | None:
        """Check whether a panel verdict already prevents quarantine."""
        return self._db.execute("SELECT 1 FROM judgments WHERE artifact_id=?", (artifact,)).fetchone()

    def quarantine(self, status: str, artifact: str) -> None:
        """Quarantine an aborted new candidate that has no recorded panel judgment."""
        self._db.execute("UPDATE artifacts SET status=? WHERE id=?", (status, artifact))

    def in_publication(self) -> bool:
        """True only within an explicitly owned core write transaction."""
        return getattr(self._db, "atomic_depth", 0) > 0
