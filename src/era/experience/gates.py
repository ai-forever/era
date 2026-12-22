"""Owner decisions for proposed external writes and sends. Expired decisions grant no permission."""

from __future__ import annotations

from ..storage import database as db
from ..storage.pg import PgConnection as Connection


GATE_TTL_S = 3600
KINDS = ("запись-вне-outputs", "отправка-наружу", "другое")


def request(agent_id: str, action: str, kind: str = "другое") -> dict:
    """Record an agent action awaiting an explicit decision and return its gate ID."""
    if kind not in KINDS:
        kind = "другое"
    gid = db.new_id("gate")
    with db.atomic() as c:
        c.execute(
            "INSERT INTO gate_requests (id, agent_id, action, kind, created_at, expires_at) VALUES (?,?,?,?,?,?)",
            (gid, agent_id, action, kind, db.now(), db.now() + GATE_TTL_S),
        )
        db.log("гейт.запрос", gid, {"агент": agent_id, "вид": kind})
    return {"gate_id": gid, "status": "ожидает", "note": "Show the action to the owner. Execution requires their explicit approval."}


def decide(gate_id: str, allow: bool, decided_by: str = "", reason: str = "") -> dict:
    """Apply an approval or denial to the identified gate and return the resulting state."""
    with db.atomic() as c:
        return _decide(c, gate_id, allow, decided_by, reason)


def _expire(c: Connection, gate_id: str) -> int:
    cursor = c.execute("UPDATE gate_requests SET status='истекло' WHERE id=? AND status='ожидает'", (gate_id,))
    if cursor.rowcount:
        db.log("гейт.истёк", gate_id)
    return cursor.rowcount


def _decide(c: Connection, gate_id: str, allow: bool, decided_by: str, reason: str) -> dict:
    g = c.execute("SELECT * FROM gate_requests WHERE id=?", (gate_id,)).fetchone()
    if not g:
        raise ValueError(f"Request not found: {gate_id}")
    if g["status"] != "ожидает":
        return {"gate_id": gate_id, "already_decided": True, "status": g["status"]}
    if g["expires_at"] < db.now():
        _expire(c, gate_id)
        return {"gate_id": gate_id, "status": "истекло", "note": "The request expired. The action is denied."}
    from ..foundation import config as _cfg

    decided_by = decided_by or _cfg.USER_NAME
    status = "разрешено" if allow else "запрещено"
    c.execute("UPDATE gate_requests SET status=?, decided_by=?, reason=?, decided_at=? WHERE id=?", (status, decided_by, reason[:300], db.now(), gate_id))
    c.commit()
    db.log("гейт.решение", gate_id, {"статус": status})
    return {"gate_id": gate_id, "status": status}


def expire_stale() -> int:
    """Expire overdue pending gates and return the number updated."""
    with db.atomic() as c:
        rows = c.execute("SELECT id FROM gate_requests WHERE status='ожидает' AND expires_at < ?", (db.now(),)).fetchall()
        return sum(_expire(c, row["id"]) for row in rows)
