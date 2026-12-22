"""Logical memory snapshots and restoration of saved state."""

from __future__ import annotations

from era.storage import database as db
from era.storage.memory_snapshots import SnapshotRows


# Memory snapshots and rollback.


def snapshot(note: str = "") -> str:
    """Save a logical memory snapshot and return its ID for a later rollback."""
    with db.atomic() as c:
        store = SnapshotRows(c)
        payload = store.core_state()
        payload.update(store.related_state())
        sid = db.new_id("snp")
        store.insert(sid, note, payload, db.now())
        db.log("снимок.создан", sid, {"note": note})
    return sid


def rollback(snapshot_id: str) -> dict:
    """Restore the snapshot's artifact state, weights and reputation while retaining historical records created afterwards."""
    with db.atomic() as c:
        return _restore_state(snapshot_id, SnapshotRows(c))


def _restore_state(snapshot_id: str, store: SnapshotRows) -> dict:
    p = store.payload(snapshot_id)
    auto = snapshot(note=f"авто перед откатом к {snapshot_id}")
    store.restore_related(p)
    newer = store.restore(p)
    db.log("снимок.откат", snapshot_id, {"страховочный": auto, "ретировано_новых": len(newer)})
    return {
        "rolled_back_to": snapshot_id,
        "safety_snapshot": auto,
        "restored": {"artifacts": len(p["artifacts"]), "weights": len(p["weights"])},
        "retired_created_after": newer,
        "scope": "память (статусы/веса/репутация; журнал, задачи и агенты не откатываются)",
    }
