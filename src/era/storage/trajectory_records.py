"""Persistence for trajectory; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import READ_ONLY_SNAPSHOT_SQL, Row
from .records import Records


class TrajectoryRecords(Records):
    """Keep declared plans and their immutable observations bound to exact deliveries."""

    def plan(self, plan_id: str) -> Row | None:
        """Read the original plan for a pinned delivery revision."""
        return self._db.execute("SELECT * FROM trajectory_plans WHERE id=?", (plan_id,)).fetchone()

    def has_reports(self, borrow: str) -> Row | None:
        """Check whether reported outcomes already prevent creation of a new expectation."""
        return self._db.execute("SELECT 1 FROM application_reports WHERE borrow_id=? LIMIT 1", (borrow,)).fetchone()

    def save_plan(
        self,
        plan_id: str,
        borrow: str,
        revision: str,
        encoded: str,
        digest: str,
        created: float,
        expires: float,
    ) -> None:
        """Store the exact expected steps, their digest and the borrow's deadline."""
        self._db.execute(
            "INSERT INTO trajectory_plans(id,borrow_id,revision_id,plan_json,plan_sha256,created_at,expires_at) VALUES(?,?,?,?,?,?,?)",
            (plan_id, borrow, revision, encoded, digest, created, expires),
        )

    def observation_digest(self, event_id: str) -> Row | None:
        """Read the digest of an immutable observation keyed by plan and event."""
        return self._db.execute("SELECT payload_sha256 FROM trajectory_observations WHERE id=?", (event_id,)).fetchone()

    def insert_observation(
        self,
        observation: str,
        plan: str,
        event: str,
        payload_json: str,
        checksum: str,
        observed_at: float,
    ) -> None:
        """Insert the first submitted observation for this plan and event."""
        self._db.execute(
            "INSERT OR IGNORE INTO trajectory_observations(id,plan_id,event_id,payload_json,payload_sha256,observed_at) VALUES(?,?,?,?,?,?)",
            (observation, plan, event, payload_json, checksum, observed_at),
        )

    def plans_for_borrow(self, borrow: str) -> list[Row]:
        """List the exact delivery revision plans in stable creation order."""
        return self._db.execute("SELECT * FROM trajectory_plans WHERE borrow_id=? ORDER BY created_at,id", (borrow,)).fetchall()

    def observations_until(self, plan: str, wallclock: float) -> list[Row]:
        """List witnessed events in effective time order, breaking ties by insertion order."""
        return self._db.execute(
            "SELECT * FROM trajectory_observations WHERE plan_id=? AND observed_at<=? ORDER BY observed_at,rowid", (plan, wallclock)
        ).fetchall()

    def record_observation(
        self,
        observation: str,
        plan: str,
        event: str,
        encoded: str,
        digest: str,
        at: float,
    ) -> None:
        """Accept an identical replay and reject a conflicting observation for the same event."""
        self.insert_observation(observation, plan, event, encoded, digest, at)
        stored = self.observation_digest(observation)
        if not stored or stored[0] != digest:
            raise ValueError("trajectory observation replay conflict")

    def observed_plan(self, plan_id: str, now: float) -> tuple[Row | None, list[Row]]:
        """Read a plan and its observations at the given time from the same read snapshot."""
        outer = not self._db.in_transaction
        with self._db:
            if outer:
                self._db.execute(READ_ONLY_SNAPSHOT_SQL)
            plan = self.plan(plan_id)
            return plan, self.observations_until(plan_id, now) if plan else []
