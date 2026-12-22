"""Statements for envs operations."""

from .pg import PgCursor, Row
from .records import Records


class HarnessRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def insert_candidate(self, harness_id: str, environment: str, version: int, tools: str, limits: str, interventions: str, parent_id: str, at: float) -> None:
        """Insert candidate within the caller's transaction."""
        self._db.execute(
            "INSERT INTO harnesses (id, env, version, tools, limits, interventions, status, parent_id, created_at) VALUES (?,?,?,?,?,?, 'кандидат', ?, ?)",
            (harness_id, environment, version, tools, limits, interventions, parent_id, at),
        )

    def active_agents(self, environment: str) -> PgCursor:
        """Iterate matching rows for active agents in database order."""
        return self._db.execute("SELECT * FROM agents WHERE env=? AND status='активен' ORDER BY generation DESC,id", (environment,))

    def active_environment(self, name: str) -> Row | None:
        """Return the matching row for active environment, or None when absent."""
        return self._db.execute("SELECT * FROM environments WHERE name=? AND active=1", (name,)).fetchone()

    def active_harness(self, environment: str) -> Row | None:
        """Return the matching row for active harness, or None when absent."""
        return self._db.execute("SELECT * FROM harnesses WHERE env=? AND status='активен' ORDER BY version DESC LIMIT 1", (environment,)).fetchone()

    def recent_learning_outcomes(self, environment: str) -> list[Row]:
        """Return matching rows for recent learning outcomes from the current transaction."""
        return self._db.execute(
            "SELECT b.outcome, b.mismatch FROM borrows b JOIN agents a ON b.agent_id=a.id LEFT "
            "JOIN tasks t ON t.id=b.task_id WHERE a.env=? AND b.closed_at IS NOT NULL AND "
            "b.learning_allowed=1 AND (t.learning_allowed=1 OR b.task_id IS NULL) ORDER BY "
            "b.closed_at DESC,b.id LIMIT 12",
            (environment,),
        ).fetchall()

    def reject_candidate(self, harness_id: str) -> None:
        """Reject candidate within the caller's transaction."""
        self._db.execute("UPDATE harnesses SET status='отклонён' WHERE id=?", (harness_id,))

    def deploy_candidate(self, score: float, harness_id: str) -> None:
        """Deploy candidate within the caller's transaction."""
        self._db.execute("UPDATE harnesses SET status='активен', polygon_score=? WHERE id=?", (score, harness_id))

    def displace(self, harness_id: str) -> None:
        """Displace within the caller's transaction."""
        self._db.execute("UPDATE harnesses SET status='вытеснен' WHERE id=?", (harness_id,))

    def reject_scored_candidate(self, score: float, harness_id: str) -> None:
        """Reject scored candidate within the caller's transaction."""
        self._db.execute("UPDATE harnesses SET status='отклонён', polygon_score=? WHERE id=?", (score, harness_id))

    def harness(self, harness_id: str) -> Row | None:
        """Return the matching row for harness, or None when absent."""
        return self._db.execute("SELECT * FROM harnesses WHERE id=?", (harness_id,)).fetchone()

    def candidate_state(self, harness_id: str) -> Row | None:
        """Return the matching row for candidate state, or None when absent."""
        return self._db.execute("SELECT env,parent_id,status FROM harnesses WHERE id=?", (harness_id,)).fetchone()

    def active_environment_names(self) -> list[Row]:
        """Return matching rows for active environment names from the current transaction."""
        return self._db.execute("SELECT name FROM environments WHERE active=1").fetchall()
