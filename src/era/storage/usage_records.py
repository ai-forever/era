"""Read the model attempt ledger and activity counts from the caller's connection."""

from .pg import Row
from collections.abc import Sequence
from .records import Records


class UsageRecords(Records):
    def model_attempts(self, since: float | None, task_id: str, execution_id: str, operation_id: str, borrow_id: str, phase: str) -> list[Row]:
        """Return attempts in the requested scope, including rows with an unknown cost."""
        clauses: list[str] = []
        params: list[str | float] = []
        for key, value in (("task_id", task_id), ("execution_id", execution_id), ("operation_id", operation_id), ("borrow_id", borrow_id), ("phase", phase)):
            if value:
                clauses.append(f"{key}=?")
                params.append(value)
        if since is not None:
            clauses.append("started_at>=?")
            params.append(since)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return self._db.execute("SELECT * FROM llm_attempts" + where, params).fetchall()

    def counts(self, readable: Sequence[str]) -> tuple[Row, Row]:
        """Count all artifacts, active artifacts, readable artifacts, and open and closed borrows."""
        artifacts = self._db.execute(
            "SELECT COUNT(*), COUNT(CASE WHEN retired=0 THEN 1 END), COUNT(CASE WHEN retired=0 AND status IN (?,?,?,?) THEN 1 END) FROM artifacts", readable
        ).required_row()
        borrows = self._db.execute("SELECT COUNT(*), COUNT(closed_at) FROM borrows").required_row()
        return artifacts, borrows
