"""Persistence for heartbeat; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from .records import Records


class HeartbeatRecords(Records):
    def pending_gates(self, timestamp: float) -> list[Row]:
        """List pending decisions whose admission window has not expired."""
        return self._db.execute(
            "SELECT id, agent_id, kind, action FROM gate_requests WHERE status='ожидает' AND (expires_at IS NULL OR expires_at>?)", (timestamp,)
        ).fetchall()

    def pending_mindset(self) -> list[Row]:
        """List mindset proposals awaiting a decision."""
        return self._db.execute("SELECT id, part, rationale FROM mindset WHERE status='предложение'").fetchall()

    def flagged_agents(self) -> list[Row]:
        """List active agents explicitly marked for rebuilding."""
        return self._db.execute("SELECT id FROM agents WHERE status='активен' AND needs_rebuild=1").fetchall()

    def open_borrow_count(self) -> Row:
        """Count borrows that still require an outcome."""
        return self._aggregate(self._db.execute("SELECT COUNT(*) FROM borrows WHERE closed_at IS NULL").fetchone())

    def agents_ready_after_closures(self, minimum: int) -> list[str]:
        """Find active unflagged agents with enough learning-eligible closes since birth."""
        rows = self._db.execute(
            "SELECT a.id FROM agents AS a WHERE a.status='активен' AND a.needs_rebuild=0 "
            "AND (SELECT COUNT(*) FROM borrows AS b WHERE b.agent_id=a.id "
            "AND b.learning_allowed=1 AND b.closed_at>a.born_at)>=?",
            (minimum,),
        )
        return [row[0] for row in rows]

    def harness_failures(self, environment: str, since: float) -> Row:
        """Count eligible failures after the environment's current harness was created."""
        return self._aggregate(
            self._db.execute(
                "SELECT COUNT(*) FROM borrows b JOIN agents a ON b.agent_id=a.id WHERE a.env=? AND "
                "b.outcome='неудача' AND b.mismatch!='' AND b.learning_allowed=1 AND b.closed_at>?",
                (environment, since),
            ).fetchone()
        )

    def expire_sessions(self, since: float) -> None:
        """Remove inactive client sessions older than the maintenance horizon."""
        self._db.execute("DELETE FROM client_sessions WHERE last_seen < ?", (since,))

    def save_metrics(self, snapshot_id: str, timestamp: float, payload: str) -> None:
        """Save the measured metrics with their observation time."""
        self._db.execute("INSERT INTO metric_snapshots (id, at, payload) VALUES (?,?,?)", (snapshot_id, timestamp, payload))

    def pending_verifications(self) -> list[Row]:
        """List learning-eligible tasks with outstanding successful outcomes to verify."""
        return self._db.execute(
            "SELECT DISTINCT b.task_id FROM borrows b JOIN tasks t ON b.task_id=t.id WHERE "
            "b.outcome='успех' AND b.verified IS NULL AND b.closed_at IS NOT NULL AND t.result_note!='' "
            "AND b.learning_allowed=1 AND t.learning_allowed=1 AND NOT EXISTS (SELECT 1 FROM operations "
            "o WHERE o.logical_key='report:' || t.id)"
        ).fetchall()

    def event_count(self) -> Row:
        """Count audit events since the most recent accepted mindset proposal."""
        return self._aggregate(self._db.execute("SELECT COUNT(*) FROM events").fetchone())

    def has_mindset(self) -> Row | None:
        """Test whether an existing proposal still needs an owner decision."""
        return self._db.execute("SELECT 1 FROM mindset WHERE status='предложение'").fetchone()
