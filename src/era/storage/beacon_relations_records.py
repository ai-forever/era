"""Statements for beacon relations operations."""

from .pg import PgCursor, Row
from .records import Records


class RelationRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def touching(self, artifact_id: str) -> PgCursor:
        """List active predecessor restrictions with stable direction and scopes."""
        return self._db.execute(
            "SELECT * FROM artifact_relations WHERE state='accepted' AND relation!='alternative' AND (src=? OR dst=?) ORDER BY id", (artifact_id, artifact_id)
        )

    def accepted(self) -> PgCursor:
        """Iterate matching rows for accepted in database order."""
        return self._db.execute("SELECT * FROM artifact_relations WHERE state='accepted' ORDER BY id")

    def record_first_verdict(
        self,
        relation_id: str,
        source_id: str,
        source_version: int,
        target_id: str,
        target_version: int,
        relation: str,
        scope: str,
        evidence: str,
        state: str,
        at: float,
    ) -> None:
        """Record first verdict within the caller's transaction."""
        self._db.execute(
            "INSERT INTO "
            "artifact_relations(id,src,src_version,dst,dst_version,relation,scope_json,evidence_json,state,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
            (relation_id, source_id, source_version, target_id, target_version, relation, scope, evidence, state, at),
        )

    def recorded_verdict(
        self, relation_id: str, source_id: str, source_version: int, target_id: str, target_version: int, relation: str, scope: str
    ) -> Row | None:
        """Return the matching row for recorded verdict, or None when absent."""
        return self._db.execute(
            "SELECT state, evidence_json FROM artifact_relations WHERE id=? AND src=? AND "
            "src_version=? AND dst=? AND dst_version=? AND relation=? AND scope_json=?",
            (relation_id, source_id, source_version, target_id, target_version, relation, scope),
        ).fetchone()

    def all_relations(self) -> PgCursor:
        """Iterate matching rows for all relations in database order."""
        return self._db.execute("SELECT * FROM artifact_relations ORDER BY id")

    def snapshot(self) -> list[dict]:
        """Capture relation rows in the canonical ordering of the relation ledger."""
        return [dict(row) for row in self.all_relations()]

    def restore(self, rows: list[dict]) -> None:
        """Replace the captured rows after checking the table and column contract."""
        columns = [r[1] for r in self._db.execute("PRAGMA table_info(artifact_relations)")]
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(columns):
                raise ValueError("invalid_relation_snapshot")
        self._db.execute("DELETE FROM artifact_relations")
        for row in rows:
            self._db.execute(
                "INSERT INTO artifact_relations(" + ",".join(columns) + ") VALUES(" + ",".join("?" for _ in columns) + ")", [row[k] for k in columns]
            )
