"""Statements for provenance operations."""

from .pg import PgCursor, Row
from .records import Records


class LineageRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def sources(self, derived_id: str) -> PgCursor:
        """Iterate matching rows for sources in database order."""
        return self._db.execute("SELECT * FROM derivation_sources WHERE derived_id=?", (derived_id,))

    def open_reviews(self, derived_id: str) -> PgCursor:
        """Iterate matching rows for open reviews in database order."""
        return self._db.execute("SELECT * FROM derivation_reviews WHERE derived_id=? AND state!='resolved'", (derived_id,))

    def resolve_review(self, state: str, resolution: str, review_id: str) -> None:
        """Resolve review within the caller's transaction."""
        self._db.execute("UPDATE derivation_reviews SET state=?,resolution_json=? WHERE id=?", (state, resolution, review_id))

    def insert_review(
        self, review_id: str, derived_id: str, source_id: str, state: str, reason: str, affected: str, scope: str, resolution: str, at: float
    ) -> None:
        """Insert review within the caller's transaction."""
        self._db.execute(
            "INSERT OR IGNORE INTO "
            "derivation_reviews(id,derived_id,source_id,state,reason,affected_json,scope_json,resolution_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (review_id, derived_id, source_id, state, reason, affected, scope, resolution, at),
        )

    def insert_source(self, derived_id: str, source_id: str, version: int, content_hash: str, obligations: str, scope: str, at: float) -> None:
        """Insert source within the caller's transaction."""
        self._db.execute(
            "INSERT INTO derivation_sources(derived_id,source_id,source_version,source_sha256,obligations_json,scope_json,created_at) VALUES(?,?,?,?,?,?,?)",
            (derived_id, source_id, version, content_hash, obligations, scope, at),
        )

    def insert_source_snapshot(self, derived_id: str, source_id: str, payload: str) -> None:
        """Insert source snapshot within the caller's transaction."""
        self._db.execute("INSERT INTO derivation_source_snapshots(derived_id,source_id,source_json) VALUES(?,?,?)", (derived_id, source_id, payload))

    def source_snapshot(self, derived_id: str, source_id: str) -> Row | None:
        """Return the matching row for source snapshot, or None when absent."""
        return self._db.execute("SELECT source_json FROM derivation_source_snapshots WHERE derived_id=? AND source_id=?", (derived_id, source_id)).fetchone()

    def reviews(self, derived_id: str, source_id: str) -> list[Row]:
        """Return matching rows for reviews from the current transaction."""
        return self._db.execute(
            "SELECT * FROM derivation_reviews WHERE derived_id=? AND source_id=? ORDER BY created_at DESC,id DESC", (derived_id, source_id)
        ).fetchall()

    def dependants(self, source_id: str) -> list[Row]:
        """Return matching rows for dependants from the current transaction."""
        return self._db.execute("SELECT * FROM derivation_sources WHERE source_id=?", (source_id,)).fetchall()

    def review(self, review_id: str) -> Row | None:
        """Return the matching row for review, or None when absent."""
        return self._db.execute("SELECT * FROM derivation_reviews WHERE id=?", (review_id,)).fetchone()

    def existing_source(self, derived_id: str, source_id: str) -> Row | None:
        """Return the matching row for existing source, or None when absent."""
        return self._db.execute(
            "SELECT derived_id,source_id,source_version,source_sha256,obligations_json,scope_json FROM derivation_sources WHERE derived_id=? AND source_id=?",
            (derived_id, source_id),
        ).fetchone()

    def source_ids(self, derived_id: str) -> PgCursor:
        """Iterate matching rows for source ids in database order."""
        return self._db.execute("SELECT source_id FROM derivation_sources WHERE derived_id=?", (derived_id,))

    def restore(self, payload: dict[str, list[dict]]) -> None:
        """Replace the captured rows after checking the table and column contract."""
        if set(payload) != {"derivation_sources", "derivation_reviews", "derivation_source_snapshots"}:
            raise ValueError("lineage snapshot tables mismatch")
        for table, rows in payload.items():
            self._db.execute("DELETE FROM " + table)
            cols = [r[1] for r in self._db.execute("PRAGMA table_info(" + table + ")")]
            for row in rows:
                if set(row) != set(cols):
                    raise ValueError("lineage snapshot columns mismatch")
                self._db.execute(
                    "INSERT INTO " + table + "(" + ",".join(cols) + ") VALUES(" + ",".join("?" for _ in cols) + ")", tuple(row[col] for col in cols)
                )

    def snapshot(self) -> dict[str, list[dict]]:
        """Read all three lineage tables without changing their order or committing."""
        return {
            name: [dict(row) for row in self._db.execute("SELECT * FROM " + name)]
            for name in ("derivation_sources", "derivation_reviews", "derivation_source_snapshots")
        }
