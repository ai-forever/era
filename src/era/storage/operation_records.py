"""Persistence for operations; composed operations use the caller\'s connection."""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
from .pg import Row
from .records import Records, is_frozen


class OperationRecords(Records):
    @contextmanager
    def proposal_guard(self, operation_id: str) -> Iterator[bool]:
        """Keep concurrent proposals from stealing a live writer's operation.

        Only the exact version request is leased. No database transaction
        remains open during review. A disconnected backend loses this lock.
        """
        key = f"proposal:{self._db.schema}:{operation_id}"
        self._db.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,1))", (key,))
        held = self._db.execute("SELECT pg_try_advisory_lock(hashtextextended(?,0))", (key,)).required_row()[0]
        try:
            yield bool(held)
        finally:
            if held and not self._db.closed:
                self._db.execute("SELECT pg_advisory_unlock(hashtextextended(?,0))", (key,))

    def is_frozen(self) -> bool:
        """Read the frozen flag for the active database on this transaction."""
        return is_frozen(self._db)

    def operation(self, operation_id: str) -> Row | None:
        """Read the durable state and original request by operation identifier."""
        return self._db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()

    def publication_held(self, operation_id: str, predispatch_id: str) -> Row | None:
        """Check both the publication and the pre-dispatch holds for this operation."""
        return self._db.execute(
            "SELECT 1 FROM publication_holds WHERE operation_id=? UNION ALL SELECT 1 FROM predispatch_report_holds WHERE operation_id=?",
            (operation_id, predispatch_id),
        ).fetchone()

    def held_submission(self, operation_id: str, logical_key: str) -> Row | None:
        """Resolve a previously held submission by its identifier or original key."""
        return self._db.execute(
            "SELECT operation_id FROM predispatch_report_holds WHERE operation_id=? OR logical_key=?", (operation_id, logical_key)
        ).fetchone()

    def owner(self) -> str:
        """Return the current connection's durable operation token."""
        return self._db.operation_owner()

    def owner_active(self, token: str) -> bool:
        """A foreign writer is live while its session owns the token lock."""
        if token == self.owner():
            return True
        return not self._db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(?, 2))", (token,)).required_row()[0]

    def original(self, operation_id: str, logical_key: str) -> Row | None:
        """Look for a request using either of its two uniqueness constraints."""
        # If the request crosses two different receipts, the explicit ID
        # must win so the caller detects a conflict instead of replaying the other key.
        return self._db.execute(
            "SELECT * FROM operations WHERE id=? OR logical_key=? ORDER BY (id=?) DESC LIMIT 1 FOR UPDATE",
            (operation_id, logical_key, operation_id),
        ).fetchone()

    def take_ownership(self, owner: str, operation_id: str) -> None:
        """Claim an interrupted operation before marking its outcome unknown."""
        self._db.execute("UPDATE operations SET owner=? WHERE id=?", (owner, operation_id))

    def resume_report(self, owner: str, timestamp: float, operation_id: str) -> None:
        """Reopen a resumable report under its new owner."""
        self._db.execute("UPDATE operations SET state='pending',owner=?,error='{}',updated_at=? WHERE id=?", (owner, timestamp, operation_id))

    def insert(
        self,
        operation_id: str,
        kind: str,
        logical_key: str,
        digest: str,
        encoded: str,
        owner: str,
        created: float,
        timestamp: float,
    ) -> bool:
        """Claim either unique key, leaving a concurrent winner's receipt intact."""
        return (
            self._db.execute(
                "INSERT INTO operations (id,kind,logical_key,payload_hash,payload,state,owner,created_at,updated_at) VALUES (?,?,?,?,?,'pending',?,?,?) ON CONFLICT DO NOTHING",
                (operation_id, kind, logical_key, digest, encoded, owner, created, timestamp),
            ).rowcount
            == 1
        )

    def save_checkpoint(
        self,
        stage: str,
        encoded: str,
        timestamp: float,
        operation_id: str,
        owner: str,
    ) -> int:
        """Save a checkpoint only for a pending operation still owned by this process."""
        return self._db.execute(
            "UPDATE operations SET stage=?,data=?,updated_at=? WHERE id=? AND state='pending' AND owner=?", (stage, encoded, timestamp, operation_id, owner)
        ).rowcount

    def complete(self, encoded: str, timestamp: float, operation_id: str, owner: str) -> int:
        """Publish a terminal result once under the original ownership fence."""
        return self._db.execute(
            "UPDATE operations SET state='completed',stage='completed',result=?,error='{}',updated_at=? WHERE id=? AND state='pending' AND owner=?",
            (encoded, timestamp, operation_id, owner),
        ).rowcount

    def fail(self, state: str, error: str, timestamp: float, operation_id: str, owner: str) -> int:
        """Attach the failure or unknown outcome only to a still-pending operation."""
        return self._db.execute(
            "UPDATE operations SET state=?,error=?,updated_at=? WHERE id=? AND state='pending' AND owner=?", (state, error, timestamp, operation_id, owner)
        ).rowcount

    def rollback_uncommitted(self) -> None:
        """Discard incomplete effects before the caller records the interruption."""
        if self._db.in_transaction:
            self._db.rollback()
