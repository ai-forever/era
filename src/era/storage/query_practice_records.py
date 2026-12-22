"""Statements for query practice operations."""

from .pg import Row
from .records import Records


class PracticeDeliveryRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def last_closed(self, task_id: str, protocol: str) -> Row | None:
        """Return the matching row for last closed, or None when absent."""
        return self._db.execute(
            "SELECT id FROM borrows WHERE task_id=? AND practice_protocol=? AND closed_at IS NOT NULL ORDER BY closed_at DESC LIMIT 1", (task_id, protocol)
        ).fetchone()

    def other_pending(self, borrow_id: str, artifact_id: str) -> Row | None:
        """Return the matching row for other pending, or None when absent."""
        return self._db.execute(
            "SELECT artifact_id FROM application_reports WHERE borrow_id=? AND verification='claimed' AND artifact_id!=?", (borrow_id, artifact_id)
        ).fetchone()
