"""Persistence for judges; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from .records import Records


class JudgeRecords(Records):
    def lock_publication(self) -> None:
        """Exclude concurrent writes (including new rows) during the final novelty scan.

        A row lock cannot cover an empty address. Acquire before any row locks,
        and only after all model calls. Plain reads remain available.
        """
        self._db.execute("LOCK TABLE artifacts IN SHARE ROW EXCLUSIVE MODE")

    def artifact(self, artifact_id: str | None) -> Row | None:
        """Read the content and its row revision in the same snapshot."""
        return self._db.execute("SELECT *,xmin::text AS panel_epoch FROM artifacts WHERE id=?", (artifact_id,)).fetchone()

    def state_token(self, artifact: str) -> str:
        """Pin the candidate row, including a quarantine removed before commit."""
        return str(self._db.execute("SELECT xmin::text FROM artifacts WHERE id=?", (artifact,)).required_row()[0])

    def lock_panel(self, ids: list[str]) -> dict[str, dict]:
        """Serialize decisions and revalidate the exact target set under the same locks."""
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        return {
            r["id"]: dict(r) for r in self._db.execute(f"SELECT *,xmin::text AS panel_epoch FROM artifacts WHERE id IN ({marks}) ORDER BY id FOR UPDATE", ids)
        }

    def recorded_votes(self, artifact: str) -> list[Row]:
        """Read the actual votes before replaying a previously recorded panel."""
        return self._db.execute("SELECT judge,verdict,model,reason FROM judgments WHERE artifact_id=? ORDER BY judge", (artifact,)).fetchall()

    def neighbors(self, class_key: str, artifact: str) -> list[Row]:
        """List other live materials in the candidate's class in ID order."""
        return self._db.execute("SELECT * FROM artifacts WHERE class_key=? AND id!=? AND retired=0 ORDER BY id", (class_key, artifact)).fetchall()

    def has_verdict(self, artifact: str) -> Row | None:
        """Check whether a completed panel receipt is already recorded."""
        return self._db.execute("SELECT 1 FROM events WHERE kind='панель.вердикт' AND ref=?", (artifact,)).fetchone()

    def has_judgments(self, artifact: str) -> Row | None:
        """Detect prior votes even when a panel receipt is missing."""
        return self._db.execute("SELECT 1 FROM judgments WHERE artifact_id=? LIMIT 1", (artifact,)).fetchone()

    def verdict_pair(self, artifact: str) -> list[Row]:
        """Read at most two verdicts to detect an ambiguous prior publication."""
        return self._db.execute("SELECT detail FROM events WHERE kind='панель.вердикт' AND ref=? LIMIT 2", (artifact,)).fetchall()

    def latest_verdict(self, artifact: str) -> Row | None:
        """Read the most recent legacy panel verdict for exact replay."""
        return self._db.execute("SELECT detail FROM events WHERE kind='панель.вердикт' AND ref=? ORDER BY at DESC LIMIT 1", (artifact,)).fetchone()

    def record_vote(
        self,
        vote_id: str,
        artifact: str,
        judge: str,
        verdict: str,
        reason: str,
        at: float,
        model: str,
    ) -> None:
        """Persist each judge's vote once alongside its model and explanation."""
        self._db.execute(
            "INSERT INTO judgments (id, artifact_id, judge, verdict, reason, at, model) VALUES (?,?,?,?,?,?,?)",
            (vote_id, artifact, judge, verdict, reason, at, model),
        )

    def set_status(self, status: str, artifact: str) -> None:
        """Publish the candidate's resulting admission state."""
        self._db.execute("UPDATE artifacts SET status=? WHERE id=?", (status, artifact))

    def prior_publications(self, author: str, topic: str, excluding: list[str]) -> int:
        """Count a topic's admitted prior publications, excluding the current report's candidates."""
        marks = ",".join("?" for _ in excluding)
        row = self._db.execute(
            "SELECT COUNT(*) FROM artifacts WHERE author_id=? AND (class_key=? OR position(? in class_key)=1) "
            "AND status IN ('верифицированный','апробированный','канон') "
            f"AND id NOT IN ({marks})",
            (author, topic, topic + ".", *excluding),
        ).required_row()
        return int(row[0])
