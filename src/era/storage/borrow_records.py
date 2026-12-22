"""Persistence for borrows; composed operations use the caller\'s connection."""

from __future__ import annotations

from .pg import Row
from collections.abc import Iterator
from .records import Records


class BorrowRecords(Records):
    """Maintain borrow ownership, original deliveries, execution outcomes and expiry."""

    def lock_closure(self, borrow: str) -> Row | None:
        """Serialize competing task reports and return the committed state to the next closer."""
        return self._db.execute("SELECT * FROM borrows WHERE id=? FOR UPDATE", (borrow,)).fetchone()

    def closure_detail(self, borrow: str) -> Row | None:
        """Read the exact immutable input digest for a successful close."""
        return self._db.execute("SELECT detail FROM events WHERE kind='заимствование.закрыто' AND ref=? ORDER BY seq LIMIT 1", (borrow,)).fetchone()

    def agent_environment(self, agent: str) -> Row | None:
        """Read the environment assigned to the exact borrowing agent."""
        return self._db.execute("SELECT env FROM agents WHERE id=?", (agent,)).fetchone()

    def open(
        self,
        borrow: str,
        agent: str,
        task: str | None,
        artifacts: str,
        budget: int,
        opened: float,
        expires: float,
        allowed: int,
        protocol: str,
    ) -> None:
        """Insert the borrow and its practice protocol together with the original version listing."""
        self._db.execute(
            "INSERT INTO borrows (id, agent_id, task_id, artifact_ids, budget, opened_at, expires_at, "
            "learning_allowed,practice_protocol) VALUES (?,?,?,?,?,?,?,?,?)",
            (borrow, agent, task, artifacts, budget, opened, expires, allowed, protocol),
        )

    def successor(self, artifact: str) -> Row | None:
        """Find an unretired successor for a delivered skill or tool."""
        return self._db.execute("SELECT id, status FROM artifacts WHERE supersedes=? AND retired=0", (artifact,)).fetchone()

    def active_artifacts(self) -> Iterator[Row]:
        """Stream active artifacts in ID order when pinning a refresh corpus."""
        yield from self._db.execute("SELECT * FROM artifacts WHERE retired=0 ORDER BY id")

    def save_delivery(
        self,
        borrow: str,
        payload: str,
        digest: str,
        request: str,
        timestamp: float,
    ) -> None:
        """Insert the immutable delivery, original request, creation time and content digest."""
        self._db.execute(
            "INSERT INTO borrow_deliveries(borrow_id,payload_json,payload_sha256,request_json,created_at) VALUES(?,?,?,?,?)",
            (borrow, payload, digest, request, timestamp),
        )

    def pin_context(self, digest: str, payload: str) -> None:
        """Store canonical, content-addressed selection evidence for the lifetime of the receipt."""
        self._db.execute("INSERT INTO borrow_contexts(digest,payload) VALUES(?,?) ON CONFLICT(digest) DO NOTHING", (digest, payload))

    def load_context(self, digest: str) -> str:
        """Read the exact immutable revision. Never substitute a current graph."""
        row = self._db.execute("SELECT payload FROM borrow_contexts WHERE digest=?", (digest,)).fetchone()
        if not row:
            raise ValueError("borrow_context_missing")
        return str(row[0])

    def expiration(self, borrow: str) -> Row | None:
        """Read the original expiry bound for a borrow."""
        return self._db.execute("SELECT expires_at FROM borrows WHERE id=?", (borrow,)).fetchone()

    def delivery(self, borrow_id: str) -> Row | None:
        """Read the original receipt used to reconstruct the delivered artifacts."""
        return self._db.execute("SELECT * FROM borrow_deliveries WHERE borrow_id=?", (borrow_id,)).fetchone()

    def artifact_ids(self, borrow_id: str) -> Row | None:
        """Read the persisted artifact version listing for legacy delivery recovery."""
        return self._db.execute("SELECT artifact_ids FROM borrows WHERE id=?", (borrow_id,)).fetchone()

    def delivery_revisions(self, borrow: str) -> list[Row]:
        """Read the borrow's revision events in their durable sequence order."""
        return self._db.execute("SELECT detail FROM events WHERE kind='заимствование.ревизия' AND ref=? ORDER BY seq", (borrow,)).fetchall()

    def application_digests(self, borrow: str) -> list[Row]:
        """Return the recorded per-artifact digests for idempotent close verification."""
        return self._db.execute("SELECT artifact_id,report_sha256 FROM application_reports WHERE borrow_id=?", (borrow,)).fetchall()

    def task_learning(self, task: str) -> Row | None:
        """Look up the learning permission on the linked task."""
        return self._db.execute("SELECT learning_allowed FROM tasks WHERE id=?", (task,)).fetchone()

    def restrict_task_learning(self, allowed: int, task: str) -> None:
        """Narrow the task's learning permission when the borrow is closed."""
        self._db.execute("UPDATE tasks SET learning_allowed=LEAST(learning_allowed,?) WHERE id=?", (allowed, task))

    def add_application(
        self,
        application: str,
        artifact: str,
        borrow: str,
        agent: str,
        result: str,
        note: str,
        timestamp: float,
        verified: int,
    ) -> None:
        """Record one legacy application keyed by borrow and artifact."""
        self._db.execute(
            "INSERT OR IGNORE INTO applications (id, artifact_id, borrow_id, agent_id, result, note, at, verified) VALUES (?,?,?,?,?,?,?,?)",
            (application, artifact, borrow, agent, result, note, timestamp, verified),
        )

    def failed_applications(self, artifact: str, agent: str) -> Row | None:
        """Count failures attributed to one borrower for a particular artifact."""
        return self._db.execute("SELECT COUNT(*) FROM applications WHERE artifact_id=? AND agent_id=? AND result='неудача'", (artifact, agent)).fetchone()

    def close(
        self,
        timestamp: float,
        outcome: str,
        mismatch: str,
        applied: str,
        steps: int,
        tokens: int,
        cost: float,
        learn: int,
        borrow: str,
    ) -> None:
        """Store the terminal outcome, applied material and execution cost in the borrow."""
        self._db.execute(
            "UPDATE borrows SET closed_at=?, outcome=?, mismatch=?, applied_ids=?, exec_steps=?, exec_tokens=?, exec_cost=?, learning_allowed=? WHERE id=?",
            (timestamp, outcome, mismatch, applied, steps, tokens, cost, learn, borrow),
        )

    def retire_unavailable(self, borrow: str, timestamp: float) -> None:
        """Close a replaced technical failure without scoring it as a task outcome."""
        self._db.execute(
            "UPDATE borrows SET closed_at=?, mismatch='encoding_recovered', learning_allowed=0 WHERE id=? AND closed_at IS NULL", (timestamp, borrow)
        )

    def expire_due(self, timestamp: float) -> list[str]:
        """Expire the open borrows that crossed their deadline and return just their IDs."""
        rows = self._db.execute(
            "UPDATE borrows SET closed_at=?, outcome=NULL, learning_allowed=0, mismatch='истекло без возврата' "
            "WHERE closed_at IS NULL AND expires_at<=? RETURNING id",
            (timestamp, timestamp),
        )
        return [row[0] for row in rows]
