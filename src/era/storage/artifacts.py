"""Persistence of artifact state, class membership and their edges."""

from __future__ import annotations
from .pg import Row

import json

from .core_memory import MemoryRows


class ArtifactWrites(MemoryRows):
    def find_subnet(self, class_key: str, label: str) -> str | None:
        """Return the identifier for an exact class and label, or None if absent."""
        row = self._db.execute("SELECT id FROM subnets WHERE class_key=? AND label=?", (class_key, label)).fetchone()
        return row[0] if row else None

    def dependency_state(self, artifact_id: str) -> Row | None:
        """Read the fields needed to validate a dependency without loading its body."""
        return self._db.execute("SELECT version,retired,status,author_id FROM artifacts WHERE id=?", (artifact_id,)).fetchone()

    def successful_reports(self, artifact_id: str) -> list[Row]:
        """Count verified local success reports per agent, restricted to those permitting learning."""
        return self._db.execute(
            "SELECT agent_id,COUNT(*) n FROM application_reports WHERE artifact_id=? "
            "AND result='success' AND verification='verified' AND learning_allowed=1 GROUP BY agent_id",
            (artifact_id,),
        ).fetchall()

    def applications(self, artifact_id: str) -> list[Row]:
        """Return the outcomes and verification flags of past applications of this artifact."""
        return self._db.execute("SELECT result,agent_id,verified FROM applications WHERE artifact_id=?", (artifact_id,)).fetchall()

    def inherit_validity(self, artifact_id: str, valid_from: float | None, valid_until: float | None) -> None:
        """Set a candidate revision's validity interval during its creation transaction."""
        self._db.execute("UPDATE artifacts SET valid_from=?,valid_until=? WHERE id=?", (valid_from, valid_until, artifact_id))

    def update_status(self, artifact_id: str, status: str) -> None:
        """Set the artifact status on the caller's transaction."""
        self._db.execute("UPDATE artifacts SET status=? WHERE id=?", (status, artifact_id))

    def retire(self, artifact_id: str) -> None:
        """Exclude the saved artifact from future selection while preserving its historical row."""
        self._db.execute("UPDATE artifacts SET retired=1 WHERE id=?", (artifact_id,))

    def update_outcome(self, artifact_id: str, zone: str) -> None:
        """Persist the artifact outcome zone calculated from observed applications."""
        self._db.execute("UPDATE artifacts SET outcome_zone=? WHERE id=?", (zone, artifact_id))

    def revoke(self, artifact_id: str) -> None:
        """Mark the artifact revoked and retired within the current transaction."""
        self._db.execute("UPDATE artifacts SET status='отозван', retired=1 WHERE id=?", (artifact_id,))

        # A proposed copy or addition must not keep serving withdrawn source text.
        # No draft can retire a verified parent, even on a mixed-version chain.
        self._db.execute(
            """
            WITH RECURSIVE children(id) AS (
                SELECT CAST(? AS TEXT) UNION
                SELECT l.src FROM links l JOIN children c ON c.id=l.dst
                WHERE l.rel IN ('proposed_revision','supersedes')
            ) UPDATE artifacts SET status='отозван', retired=1
              WHERE id IN (SELECT id FROM children) AND status IN ('fa_unreviewed','fa_selected')
        """,
            (artifact_id,),
        )

    def canonical_examples(self, class_key: str, status: str, exclude: str) -> list[Row]:
        """Read other eligible canonical titles and bodies for the same class."""
        return self._db.execute(
            "SELECT title,body FROM artifacts WHERE class_key=? AND status=? AND retired=0 AND id!=?", (class_key, status, exclude)
        ).fetchall()

    def flag_affected_agents(self, artifact_id: str) -> list[str]:
        """Mark active agents using this artifact for rebuilding and return their IDs."""
        c = self._db
        affected = []
        for r in c.execute("SELECT id, config_json FROM agents WHERE status='активен'").fetchall():
            conf = json.loads(r["config_json"])
            if any(x.get("id") == artifact_id for x in conf.get("slice_ids", [])):
                c.execute("UPDATE agents SET needs_rebuild=1 WHERE id=?", (r["id"],))
                affected.append(r["id"])
        return affected
