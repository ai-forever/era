"""Persist the logical memory snapshot without modifying task history."""

from __future__ import annotations

import json
from .pg import PgConnection

from .beacon_relations_records import RelationRecords
from .lifecycle_records import LifecycleRecords
from .provenance_records import LineageRecords


class SnapshotRows:
    def __init__(self, connection: PgConnection) -> None:
        self.db = connection

    def core_state(self) -> dict:
        """Read artifact statuses, weights and reputation rows for the current snapshot."""
        return {
            "artifacts": [dict(row) for row in self.db.execute("SELECT id, status, retired FROM artifacts")],
            "weights": [dict(row) for row in self.db.execute("SELECT * FROM weights")],
            "reputation": [dict(row) for row in self.db.execute("SELECT * FROM reputation")],
        }

    def related_state(self) -> dict:
        """Read the three related sections on the same connection as the core memory snapshot."""
        return {
            "provenance": LineageRecords(self.db).snapshot(),
            "artifact_relations": RelationRecords(self.db).snapshot(),
            "lifecycle": LifecycleRecords(self.db).snapshot_restrictions(),
        }

    def restore_related(self, payload: dict) -> None:
        """Restore the three related sections inside the caller’s transaction."""
        LineageRecords(self.db).restore(payload["provenance"])
        LifecycleRecords(self.db).restore_snapshot(payload["lifecycle"])
        RelationRecords(self.db).restore(payload["artifact_relations"])

    def insert(self, snapshot_id: str, note: str, payload: dict, created: float) -> None:
        """Insert an identified logical snapshot and its payload in the caller's transaction."""
        self.db.execute(
            "INSERT INTO snapshots (id,note,payload,created_at) VALUES (?,?,?,?)", (snapshot_id, note, json.dumps(payload, ensure_ascii=False), created)
        )

    def payload(self, snapshot_id: str) -> dict:
        """Read and decode the exact snapshot, raising ValueError if it does not exist."""
        row = self.db.execute("SELECT payload FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
        if not row:
            raise ValueError(f"Snapshot not found: {snapshot_id}")
        return json.loads(row[0])

    def restore(self, p: dict) -> list[str]:
        """Restore saved status, reputation and weight rows and return the artifacts retired by this rollback."""
        snap_ids = {a["id"] for a in p["artifacts"]}
        newer = [x["id"] for x in self.db.execute("SELECT id FROM artifacts").fetchall() if x["id"] not in snap_ids]
        for aid in newer:
            self.db.execute("UPDATE artifacts SET retired=1 WHERE id=?", (aid,))
        for a in p["artifacts"]:
            self.db.execute("UPDATE artifacts SET status=?, retired=? WHERE id=?", (a["status"], a["retired"], a["id"]))
        for w in p["weights"]:
            self.db.execute(
                "INSERT INTO weights (artifact_id, w_author, w_utility, "
                "w_struct, n_ok, n_fail) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(artifact_id) DO UPDATE SET w_author=?, "
                "w_utility=?, w_struct=?, n_ok=?, n_fail=?",
                (
                    w["artifact_id"],
                    w["w_author"],
                    w["w_utility"],
                    w["w_struct"],
                    w["n_ok"],
                    w["n_fail"],
                    w["w_author"],
                    w["w_utility"],
                    w["w_struct"],
                    w["n_ok"],
                    w["n_fail"],
                ),
            )
        self.db.execute("DELETE FROM reputation")
        for rep in p["reputation"]:
            self.db.execute(
                "INSERT INTO reputation (author_id, topic, score, n_events, last_at) VALUES (?,?,?,?,?)",
                (rep["author_id"], rep["topic"], rep["score"], rep["n_events"], rep["last_at"]),
            )
        return newer
