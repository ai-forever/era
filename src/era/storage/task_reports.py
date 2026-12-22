"""Records shared by work reports and the executor's delivered-experience policy."""

from __future__ import annotations

from .pg import Row
from .records import Records


class TaskReports(Records):
    """Operate on the caller's existing transaction and thread-owned connection."""

    def closed_borrows(self, task_id: str, agent_id: str) -> list[Row]:
        """Return closed borrows for that worker and task, most recently closed first."""
        return self._db.execute(
            "SELECT id,practice_protocol FROM borrows WHERE task_id=? AND agent_id=? AND closed_at IS NOT NULL ORDER BY closed_at DESC,id DESC",
            (task_id, agent_id),
        ).fetchall()

    def has_completed_borrow(self, task_id: str, agent_id: str) -> bool:
        """An expired borrow cannot authorize a report, even when it has a close time."""
        return (
            self._db.execute(
                "SELECT 1 FROM borrows WHERE task_id=? AND agent_id=? AND closed_at IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.ref=borrows.id AND "
                "e.kind='заимствование.истекло')",
                (task_id, agent_id),
            ).fetchone()
            is not None
        )

    def has_operation(self, task_id: str) -> bool:
        """Identify modern work reports that have a durable operation eligible for inspection."""
        return self._db.execute("SELECT 1 FROM operations WHERE logical_key=?", ("report:" + task_id,)).fetchone() is not None

    def receive(self, task_id: str, result: str, journal: str, learning: bool) -> None:
        """Stage both the legacy excerpt and the complete result before verification."""
        self._db.execute(
            "UPDATE tasks SET status='обработка',result_note=?,result_full=?,journal=?,learning_allowed=? WHERE id=?",
            (result[:2000], result, journal, int(learning), task_id),
        )

    def learning_allowed(self, borrow_id: str) -> bool:
        """A missing borrow grants no right to learn from this report."""
        row = self._db.execute("SELECT learning_allowed FROM borrows WHERE id=?", (borrow_id,)).fetchone()
        return bool(row and row[0])

    def close(self, task_id: str) -> None:
        """Mark the task closed inside the transaction that finalizes its report receipt."""
        self._db.execute("UPDATE tasks SET status='закрыта' WHERE id=?", (task_id,))
