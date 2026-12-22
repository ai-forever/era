"""Side-effect free validation of the durable owner history."""

from __future__ import annotations

import json
from pathlib import Path

from ..foundation.autonomy_journal import digest
from .pg import PgConnection


def verify_chain(conn: PgConnection) -> dict:
    """Read and recompute every persisted link, including on an old journal."""
    previous = "0" * 64
    for row in conn.execute("SELECT * FROM events ORDER BY seq"):
        body = json.loads(row["body"])
        expected = digest(
            {
                "previous": previous,
                "event_id": row["event_id"],
                "session_id": row["session_id"],
                "task_key": row["task_key"],
                "kind": row["kind"],
                "body": body,
            }
        )
        if row["previous"] != previous or row["digest"] != digest(body) or row["chain"] != expected:
            raise RuntimeError("session_journal_corrupt")
        previous = expected
    return {"status": "verified", "last_chain": previous}


def require_task_links(conn: PgConnection, core: str, binding: Path) -> None:
    """Reconcile the core, local result commitments and the session journal."""
    if binding.exists():
        sid = json.loads(binding.read_text(encoding="utf-8"))["session_id"]
        if not conn.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
            raise RuntimeError("bound_session_missing")

    broken = conn.execute(
        f"SELECT 1 FROM tasks j LEFT JOIN \"{core}\".tasks t ON t.id=(j.body::json->>'task_id') "
        "LEFT JOIN standalone_task_limits l ON j.session_id=l.session_id AND j.task_key=l.task_key "
        "WHERE l.session_id IS NULL OR ((j.body::json->>'task_id') IS NOT NULL AND t.id IS NULL) LIMIT 1"
    ).fetchone()
    if broken:
        raise RuntimeError("journal_core_tasks_disagree")
    if conn.execute(
        "SELECT 1 FROM events e LEFT JOIN tasks j ON j.session_id=e.session_id AND j.task_key=e.task_key "
        "WHERE e.kind='task_result' AND (j.session_id IS NULL OR (j.body::jsonb->'report') IS DISTINCT FROM e.body::jsonb) LIMIT 1"
    ).fetchone():
        raise RuntimeError("journal_result_binding_lost")
    local = {item.stem: json.loads(item.read_text(encoding="utf8")) for item in (binding.parent / "result-commitments").glob("*.json")}
    for sid, key, report_hash in conn.execute("SELECT session_id,task_key,digest FROM events WHERE kind='task_result'"):
        if local.pop(digest([sid, key]), None) != report_hash:
            raise RuntimeError("journal_result_commitment_mismatch")
    if local:
        raise RuntimeError("journal_result_history_incomplete")
    if conn.execute(
        "SELECT 1 FROM events e LEFT JOIN standalone_task_limits l ON l.session_id=e.session_id AND l.task_key=e.task_key "
        "WHERE e.kind='task_opening' AND (l.deadline IS DISTINCT FROM (e.body::json->>'deadline')::double precision "
        "OR l.request_hash IS DISTINCT FROM (e.body::json->>'request_hash')) LIMIT 1"
    ).fetchone():
        raise RuntimeError("journal_task_deadline_mismatch")

    if conn.execute(
        "SELECT 1 FROM events e LEFT JOIN tasks j ON j.session_id=e.session_id AND j.task_key=e.task_key "
        "WHERE e.kind='task_started' AND (j.task_key IS NULL OR e.body::json->>'task_id' IS DISTINCT FROM j.body::json->>'task_id') LIMIT 1"
    ).fetchone():
        raise RuntimeError("journal_start_binding_lost")
