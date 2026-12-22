"""Persistence for verifier; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from .records import Records


class VerifierRecords(Records):
    def artifact_evidence(self, artifact: str, version: int) -> Row | None:
        """Read title and body only when the borrowed version still exists."""
        return self._db.execute("SELECT title, body, version FROM artifacts WHERE id=? AND version=?", (artifact, version)).fetchone()

    def service_agent(self, environment: str) -> Row | None:
        """Find the service verifier for one environment."""
        return self._db.execute(
            "SELECT id FROM agents WHERE status='служебный' AND class_key='government.проверка-исходов' AND env=?", (environment,)
        ).fetchone()

    def create_verifier(
        self,
        agent: str,
        name: str,
        environment: str,
        class_key: str,
        mission: str,
        breeder: str,
        clearances: str,
        configuration: str,
        timestamp: float,
        status: str,
        model: str,
    ) -> None:
        """Persist a verifier with its exact role, settings and environment."""
        self._db.execute(
            "INSERT INTO agents (id, name, env, class_key, mission, generation, parent_id, breeder, "
            "clearances, config_json, born_at, status, model) VALUES (?,?,?,?,?,1,NULL,?,?,?,?,?,?)",
            (agent, name, environment, class_key, mission, breeder, clearances, configuration, timestamp, status, model),
        )

    def addressed_borrow(self, task: str, protocol: str) -> Row | None:
        """Check whether this task must use addressed practice verification."""
        return self._db.execute("SELECT 1 FROM borrows WHERE task_id=? AND practice_protocol=? LIMIT 1", (task, protocol)).fetchone()

    def pending_successes(self, task: str) -> list[Row]:
        """Find unverified successful closures in the order they were reported."""
        return self._db.execute(
            "SELECT * FROM borrows WHERE task_id=? AND closed_at IS NOT NULL AND outcome='успех' AND verified IS NULL ORDER BY closed_at", (task,)
        ).fetchall()

    def execution_result(self, key: str) -> Row | None:
        """Read a completed execution result for independent evidence."""
        return self._db.execute("SELECT result FROM operations WHERE logical_key=? AND state='completed'", (key,)).fetchone()

    def latest_state(self, borrow: str) -> Row | None:
        """Read the latest verdict and borrow permission inside the publication transaction."""
        return self._db.execute("SELECT verified,learning_allowed FROM borrows WHERE id=?", (borrow,)).fetchone()

    def task_permission(self, task: str) -> Row | None:
        """Read whether learning remains enabled for this task."""
        return self._db.execute("SELECT learning_allowed FROM tasks WHERE id=?", (task,)).fetchone()

    def pending_permission(self, borrow: str) -> Row | None:
        """Return learning permission only while the borrow remains unverified."""
        return self._db.execute("SELECT learning_allowed FROM borrows WHERE id=? AND verified IS NULL", (borrow,)).fetchone()

    def set_verdict(self, verdict_bool: int, reason: str, borrow: str) -> None:
        """Persist the verifier's outcome with its reason."""
        self._db.execute("UPDATE borrows SET verified=?, verify_reason=? WHERE id=?", (verdict_bool, reason, borrow))

    def score_applications(self, verdict_bool: int, borrow: str) -> None:
        """Reflect the verified outcome on the affected successful applications."""
        self._db.execute("UPDATE applications SET verified=? WHERE borrow_id=? AND result='успех'", (verdict_bool, borrow))
