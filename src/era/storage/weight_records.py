"""Persistence for reputation, score components and graph-based weighting."""

from __future__ import annotations

from .pg import READ_ONLY_SNAPSHOT_SQL, Row
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from .records import Records


class WeightRecords(Records):
    """Read and update the evidence used to weight materials and authors."""

    @contextmanager
    def snapshot(self) -> Iterator[WeightRecords]:
        """Pin the weight inputs across all batches without committing the caller's transaction."""
        # SQLite let a SAVEPOINT open a transaction. Postgres needs one, so a caller without a transaction gets its own read-only one.
        opened = not self._db.in_transaction
        with self._db:
            if opened:
                self._db.execute(READ_ONLY_SNAPSHOT_SQL)
            yield self

    def snapshot_settings(self) -> dict[str, str]:
        """Read the frozen flag and effective time together for snapshot-bound scoring."""
        return {r[0]: r[1] for r in self._db.execute("SELECT key,value FROM meta WHERE key IN ('snapshot_frozen','snapshot_effective_time')")}

    def frozen_time(self) -> Row | None:
        """Return the pinned scoring time only for frozen memory."""
        return self._db.execute(
            "SELECT value FROM meta WHERE key='snapshot_effective_time' AND EXISTS (SELECT 1 FROM meta WHERE key='snapshot_frozen' AND value='1')"
        ).fetchone()

    def source_report(self, task_id: str) -> Row | None:
        """Read the durable report that can bind sibling experience to one source task."""
        return self._db.execute("SELECT payload,data FROM operations WHERE logical_key=? AND kind='report'", (f"report:{task_id}",)).fetchone()

    def reputation(self, author: str, topic: str) -> Row | None:
        """Read the author's topic score and the time of its most recent update."""
        return self._db.execute("SELECT score,last_at FROM reputation WHERE author_id=? AND topic=?", (author, topic)).fetchone()

    def update_reputation(self, author: str, topic: str, score: float, timestamp: float) -> None:
        """Store the new topic score and increment its evidence count."""
        self._db.execute(
            "INSERT INTO reputation(author_id,topic,score,n_events,last_at) VALUES(?,?,?,1,?) "
            "ON CONFLICT(author_id,topic) DO UPDATE SET score=excluded.score,"
            "n_events=reputation.n_events+1,last_at=excluded.last_at",
            (author, topic, score, timestamp),
        )

    def artifact_address(self, artifact_id: str) -> Row | None:
        """Read the beacon metadata used to select the applicable practice policy."""
        return self._db.execute("SELECT beacon_json FROM artifacts WHERE id=?", (artifact_id,)).fetchone()

    def graph(self) -> tuple[list[str], list[Row]]:
        """Read active artifact IDs and candidate edges for structural scoring."""
        nodes = [r[0] for r in self._db.execute("SELECT id FROM artifacts WHERE retired=0 AND status NOT IN ('fa_unreviewed','fa_selected')")]
        edges = self._db.execute("""SELECT l.src,l.dst,l.rel FROM links l
           JOIN artifacts a ON a.id=l.src JOIN artifacts b ON b.id=l.dst
           WHERE a.status NOT IN ('fa_unreviewed','fa_selected')
             AND b.status NOT IN ('fa_unreviewed','fa_selected')""").fetchall()
        return nodes, edges

    def active_inputs(self, ids: Sequence[str] | None = None) -> list[Row]:
        """Join active artifacts to prior weights for a full or selected score refresh."""
        sql = (
            "SELECT a.*,coalesce(w.w_struct,0) old_struct,coalesce(w.n_ok,0) old_ok,"
            "coalesce(w.n_fail,0) old_fail FROM artifacts a LEFT JOIN weights w "
            "ON w.artifact_id=a.id WHERE a.retired=0"
        )
        if ids is None:
            return self._db.execute(sql).fetchall()
        marks = ",".join("?" for _ in ids)
        return self._db.execute(sql + f" AND a.id IN ({marks})", ids).fetchall()

    def save_components(
        self,
        artifact: str,
        author: float,
        utility: float,
        structural: float,
        ok: int,
        failed: int,
        *,
        replace_structure: bool,
    ) -> None:
        """Save derived scores and optionally replace the structural component."""
        sql = (
            "INSERT INTO weights(artifact_id,w_author,w_utility,w_struct,n_ok,n_fail) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(artifact_id) DO UPDATE SET w_author=excluded.w_author,w_utility=excluded.w_utility,"
            "n_ok=excluded.n_ok,n_fail=excluded.n_fail"
        )
        if replace_structure:
            sql += ",w_struct=excluded.w_struct"
        self._db.execute(sql, (artifact, author, utility, structural, ok, failed))

    def components(self, artifact: str) -> Row | None:
        """Read one material's stored scores and kind for display and utility adjustment."""
        return self._db.execute("SELECT w.*,a.kind FROM weights w JOIN artifacts a ON a.id=w.artifact_id WHERE w.artifact_id=?", (artifact,)).fetchone()

    def component_batch(self, ids: Sequence[str]) -> list[Row]:
        """Join stored scores, kind and address information for one bounded selection batch."""
        marks = ",".join("?" for _ in ids)
        return self._db.execute(
            f"SELECT w.*,a.kind,a.beacon_json FROM weights w JOIN artifacts a ON a.id=w.artifact_id WHERE w.artifact_id IN ({marks})", ids
        ).fetchall()

    def addressed_artifacts(self, ids: Sequence[str]) -> set[str]:
        """Find the selected materials with at least one addressed practice report."""
        marks = ",".join("?" for _ in ids)
        return {r[0] for r in self._db.execute(f"SELECT DISTINCT artifact_id FROM application_reports WHERE artifact_id IN ({marks})", ids)}

    def successful_seeds(self, agent_id: str) -> list[str]:
        """Find the agent's previously successful, verified materials for personalization."""
        return [r[0] for r in self._db.execute("SELECT DISTINCT artifact_id FROM applications WHERE agent_id=? AND result='успех' AND verified=1", (agent_id,))]

    def record_application(self, artifact: str, ok: bool) -> None:
        """Increment the material's observed success or failure count."""
        column = "n_ok" if ok else "n_fail"
        self._db.execute(
            f"INSERT INTO weights(artifact_id,{column}) VALUES(?,1) ON CONFLICT(artifact_id) DO UPDATE SET {column}=weights.{column}+1", (artifact,)
        )
