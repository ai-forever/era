"""Persistence for condense; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from .records import Records


class CondenseRecords(Records):
    def successful_borrows(self) -> list[Row]:
        """Read verified, learning-eligible successes with applied materials."""
        return self._db.execute(
            "SELECT b.applied_ids FROM borrows b WHERE b.outcome='успех' AND b.verified=1 AND b.learning_allowed=1 AND b.applied_ids!='[]'"
        ).fetchall()

    def eligible_source(
        self,
        artifact: str,
        verified: str,
        proven: str,
        canonical: str,
    ) -> Row | None:
        """Check that the source still qualifies for legacy condensation."""
        return self._db.execute(
            "SELECT * FROM artifacts WHERE id=? AND retired=0 AND origin!='конденсат' AND status IN (?,?,?)", (artifact, verified, proven, canonical)
        ).fetchone()

    def live_condensate(
        self,
        artifact: str,
        revoked: str,
        rejected: str,
        quarantined: str,
    ) -> Row | None:
        """Look for an active condensate linked from this source."""
        return self._db.execute(
            "SELECT 1 FROM links l JOIN artifacts d ON d.id=l.dst WHERE l.src=? AND l.rel='condensed_into' AND d.retired=0 AND d.status NOT IN (?,?,?)",
            (artifact, revoked, rejected, quarantined),
        ).fetchone()

    def subnet_label(self, subnet: str) -> Row | None:
        """Read the display label for a proposed group's shared subnet."""
        return self._db.execute("SELECT label FROM subnets WHERE id=?", (subnet,)).fetchone()

    def linked_candidate(self, artifact: str) -> Row | None:
        """Check whether the candidate has an accepted condensation link."""
        return self._db.execute("SELECT 1 FROM links WHERE dst=? AND rel='condensed_into'", (artifact,)).fetchone()

    def verified_applications(self) -> list[Row]:
        """List exact material versions from independently verified learning successes."""
        return self._db.execute(
            "SELECT borrow_id,artifact_id,artifact_version,content_sha256 FROM application_reports WHERE"
            " result='success' AND verification='verified' AND learning_allowed=1 ORDER BY "
            "borrow_id,artifact_id"
        ).fetchall()

    def existing_pair(self, source: str, other: str) -> Row | None:
        """Check whether a live admitted derivative already covers both sources."""
        return self._db.execute(
            "SELECT 1 FROM derivation_sources d JOIN artifacts a ON a.id=d.derived_id WHERE a.retired=0 "
            "AND a.status IN ('верифицированный','апробированный','канон') AND derived_id IN (SELECT "
            "derived_id FROM derivation_sources WHERE source_id=?) AND source_id=?",
            (source, other),
        ).fetchone()

    def link_source(self, source: str, target: str, relation: str) -> None:
        """Record a source-to-condensate edge once in the publication transaction."""
        self._db.execute("INSERT OR IGNORE INTO links(src,dst,rel) VALUES(?,?,?)", (source, target, relation))
