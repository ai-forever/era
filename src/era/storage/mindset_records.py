"""Statements for mindset operations."""

from .pg import Row
from .records import Records, is_frozen


class MindsetRecords(Records):
    """Keep row selection and writes on the caller’s connection."""

    def insert_proposal(self, revision_id: str, part: str, body: str, version: int, rationale: str, at: float) -> None:
        """Insert proposal within the caller's transaction."""
        self._db.execute(
            "INSERT INTO mindset (id, part, body, version, status, proposed_by, rationale, created_at) VALUES (?,?,?,?, 'предложение', 'FA', ?, ?)",
            (revision_id, part, body, version, rationale, at),
        )

    def archive_current(self, part: str) -> None:
        """Archive current within the caller's transaction."""
        self._db.execute("UPDATE mindset SET status='архив' WHERE part=? AND status='действует'", (part,))

    def accept(self, revision_id: str) -> None:
        """Accept within the caller's transaction."""
        self._db.execute("UPDATE mindset SET status='действует' WHERE id=?", (revision_id,))

    def archive(self, revision_id: str) -> None:
        """Archive within the caller's transaction."""
        self._db.execute("UPDATE mindset SET status='архив' WHERE id=?", (revision_id,))

    def frozen(self) -> bool:
        """Return whether the learning root is frozen."""
        return is_frozen(self._db)

    def insert_seed(self, revision_id: str, part: str, body: str, at: float) -> None:
        """Insert seed within the caller's transaction."""
        self._db.execute("INSERT INTO mindset (id, part, body, version, proposed_by, created_at) VALUES (?,?,?,1,'seed',?)", (revision_id, part, body, at))

    def proposal(self, revision_id: str) -> Row | None:
        """Return the matching row for proposal, or None when absent."""
        return self._db.execute("SELECT * FROM mindset WHERE id=?", (revision_id,)).fetchone()

    def current_body(self, part: str) -> Row | None:
        """Return the matching row for current body, or None when absent."""
        return self._db.execute("SELECT body FROM mindset WHERE part=? AND status='действует' ORDER BY version DESC LIMIT 1", (part,)).fetchone()

    def has_current(self, part: str) -> Row | None:
        """Return the matching row for has current, or None when absent."""
        return self._db.execute("SELECT 1 FROM mindset WHERE part=? AND status='действует'", (part,)).fetchone()

    def last_version(self, part: str) -> Row:
        """Return the aggregate row for last version."""
        return self._aggregate(self._db.execute("SELECT MAX(version) FROM mindset WHERE part=?", (part,)).fetchone())

    def current_version(self, part: str) -> Row:
        """Return the aggregate row for current version."""
        return self._aggregate(self._db.execute("SELECT MAX(version) FROM mindset WHERE part=? AND status='действует'", (part,)).fetchone())

    def proposals(self) -> list[Row]:
        """Return matching rows for proposals from the current transaction."""
        return self._db.execute("SELECT id, part, version, rationale, body FROM mindset WHERE status='предложение'").fetchall()

    def recent_events(self) -> list[Row]:
        """Return matching rows for recent events from the current transaction."""
        return self._db.execute("SELECT kind, detail FROM events ORDER BY seq DESC LIMIT 15").fetchall()

    def current_revision(self, part: str) -> Row | None:
        """Return the matching row for current revision, or None when absent."""
        return self._db.execute("SELECT body, version FROM mindset WHERE part=? AND status='действует' ORDER BY version DESC LIMIT 1", (part,)).fetchone()

    def commit(self) -> None:
        """Commit pending writes when permitted by the caller’s transaction."""
        self._db.commit()
