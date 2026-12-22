"""Common base for record stores bound to the caller's database connection."""

from __future__ import annotations

from .pg import PgConnection, Row


def is_frozen(connection: PgConnection) -> bool:
    """Read the owner's freeze flag; only the exact text value '1' means frozen."""
    row = connection.execute("SELECT value FROM meta WHERE key='snapshot_frozen'").fetchone()
    return bool(row and row[0] == "1")


class Records:
    """Keep row selection and writes on the caller's connection and its transaction."""

    def __init__(self, connection: PgConnection) -> None:
        self._db = connection

    @staticmethod
    def _aggregate(row: Row | None) -> Row:
        """An ungrouped COUNT or MAX yields one row even for an empty table."""
        if row is None:
            raise RuntimeError("aggregate_row_missing")
        return row

    def task(self, task_id: str | None) -> Row | None:
        """Return the exact task row, or None when absent."""
        return self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    def borrow(self, borrow_id: str | None) -> Row | None:
        """Return the exact borrow row, or None when absent."""
        return self._db.execute("SELECT * FROM borrows WHERE id=?", (borrow_id,)).fetchone()

    def artifact(self, artifact_id: str | None) -> Row | None:
        """Return the exact artifact row, or None when absent."""
        return self._db.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
