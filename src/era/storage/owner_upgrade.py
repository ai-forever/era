"""Stopped-owner migration checks for the original PostgreSQL layout."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from ..foundation.autonomy_journal import canonical, digest
from ..foundation.runtime_io import write_json
from . import database, pg, pg_namespace
from .panel_integrity import require_consistent_panels
from .pg_schema import schema_name
from .schema_readiness import require_ready
from .session_integrity import require_task_links, verify_chain


def _deadlines(conn: pg.PgConnection, raw: list[dict]) -> list[tuple[str, str, float, float]]:
    """Only original host inputs can recover the precision lost on write."""
    supplied = {}
    for row in raw:
        key = (row["session_id"], row["task_key"])
        if key in supplied:
            raise ValueError("duplicate_legacy_task")
        supplied[key] = row
    result = []
    for sid, task, old, hashed in conn.execute(
        "SELECT session_id,task_key,deadline::double precision,request_hash FROM standalone_task_limits ORDER BY session_id,task_key"
    ):
        evidence = supplied.pop((sid, task), None)
        if evidence is None or evidence.get("request_hash") != hashed:
            raise ValueError("original_deadline_and_request_hash_required")
        exact = evidence.get("deadline")
        if not isinstance(exact, (int, float)) or isinstance(exact, bool) or not math.isfinite(exact) or exact <= 0:
            raise ValueError("original_finite_epoch_required")
        rounded = conn.execute("SELECT ?::double precision::real::double precision", (exact,)).required_row()[0]
        if not (old == rounded or old == exact):
            raise ValueError("original_deadline_inconsistent")
        result.append((sid, task, old, float(exact)))
    if supplied:
        raise ValueError("unmatched_legacy_task")
    return result


def _exact_deadlines(conn: pg.PgConnection, requests: list[dict]) -> list[tuple[str, str, float, float]]:
    """Cross-check current deadlines with their original opening event or prior migration evidence."""
    typ = conn.execute(
        "SELECT data_type FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='standalone_task_limits' AND column_name='deadline'"
    ).fetchone()
    if not typ or typ[0] != "double precision":
        raise ValueError("exact_deadline_type_required")
    openings = {}
    for sid, task, body in conn.execute("SELECT session_id,task_key,body FROM events WHERE kind='task_opening'"):
        if (sid, task) in openings:
            raise ValueError("duplicate_task_opening")
        openings[sid, task] = json.loads(body)
    legacy = {key: value for key, value in conn.execute("SELECT key,value FROM journal_meta WHERE key LIKE 'legacy_deadline:%'")}
    readings = []
    for sid, task, deadline, hashed in conn.execute(
        "SELECT session_id,task_key,deadline,request_hash FROM standalone_task_limits ORDER BY session_id,task_key"
    ):
        if not math.isfinite(deadline) or deadline <= 0:
            raise ValueError("original_finite_epoch_required")
        opening = openings.pop((sid, task), None)
        if opening is not None:
            if (
                not isinstance(opening, dict)
                or not isinstance(opening.get("request"), dict)
                or opening.get("request_hash") != hashed
                or digest(opening["request"]) != hashed
                or opening.get("deadline") != deadline
            ):
                raise ValueError("task_opening_evidence_mismatch")
        else:
            value = legacy.pop("legacy_deadline:" + digest([sid, task]), None)
            prior = json.loads(value) if value else None
            if (
                not isinstance(prior, dict)
                or prior.get("original") != deadline
                or prior.get("stored") not in (deadline, conn.execute("SELECT ?::double precision::real::double precision", (deadline,)).required_row()[0])
            ):
                raise ValueError("exact_deadline_evidence_missing")
        readings.append((sid, task, deadline, deadline))
    if legacy or openings:
        raise ValueError("unmatched_deadline_evidence")
    if requests and _deadlines(conn, requests) != readings:
        raise ValueError("original_deadline_inconsistent")
    return readings


def _journal_upgrade(conn: pg.PgConnection, core: str, root: Path, requests: list[dict], apply: bool, *, exact: bool = False) -> dict:
    if apply:
        conn.execute("LOCK TABLE events, tasks, standalone_task_limits, journal_meta IN SHARE ROW EXCLUSIVE MODE")
    history = verify_chain(conn)
    last = conn.execute("SELECT seq,chain FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    if last and history["last_chain"] != last[1]:
        raise RuntimeError("session_journal_corrupt")
    if conn.execute(
        f"""SELECT 1 FROM tasks j LEFT JOIN "{core}".tasks t ON t.id=(j.body::json->>'task_id')
        LEFT JOIN standalone_task_limits l ON j.session_id=l.session_id AND j.task_key=l.task_key
        LEFT JOIN events e ON e.session_id=j.session_id AND e.task_key=j.task_key AND e.kind='task_started'
        WHERE t.id IS NULL OR l.session_id IS NULL OR e.body::json->>'task_id' IS DISTINCT FROM t.id LIMIT 1"""
    ).fetchone():
        raise RuntimeError("legacy_task_requires_reconciliation")
    if conn.execute(
        "SELECT 1 FROM events e LEFT JOIN tasks j ON j.session_id=e.session_id AND j.task_key=e.task_key "
        "WHERE e.kind IN ('task_started','task_result') AND (j.task_key IS NULL OR "
        "(e.kind='task_result' AND (j.body::jsonb->'report') IS DISTINCT FROM e.body::jsonb)) LIMIT 1"
    ).fetchone():
        raise RuntimeError("legacy_result_mismatch")
    if conn.execute(
        "SELECT 1 FROM tasks j WHERE j.body::jsonb->'report' IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM events e WHERE e.kind='task_result' AND e.session_id=j.session_id AND e.task_key=j.task_key) LIMIT 1"
    ).fetchone():
        raise RuntimeError("legacy_result_missing")
    binding = root / "session-binding.json"
    if binding.exists():
        sid = json.loads(binding.read_text(encoding="utf-8-sig"))["session_id"]
        if not conn.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
            raise RuntimeError("legacy_session_missing")
    if exact:
        require_task_links(conn, core, binding)
    readings = _exact_deadlines(conn, requests) if exact else _deadlines(conn, requests)
    results = {digest([sid, key]): sha for sid, key, sha in conn.execute("SELECT session_id,task_key,digest FROM events WHERE kind='task_result'")}
    receipts = root / "result-commitments"
    for file in receipts.glob("*.json"):
        if results.get(file.stem) != json.loads(file.read_text(encoding="utf-8")):
            raise RuntimeError("result_commitment_conflict")
    tip = conn.execute("SELECT value FROM journal_meta WHERE key='chain_tip'").fetchone()
    previous = conn.execute(f"""SELECT value FROM "{core}".meta WHERE key='owner_journal_head'""").fetchone()
    if (tip and (not last or tip[0] != canonical([last[0], last[1]]))) or (previous and (not last or previous[0] != last[1])):
        raise RuntimeError("legacy_inconsistent_head")
    if exact and last and (not tip or not previous):
        raise RuntimeError("legacy_inconsistent_head")
    if apply:
        # Preserve whatever precision exists for historical interrupts, then
        # store subsequent timestamps without the old epoch rounding.
        conn.execute("ALTER TABLE IF EXISTS standalone_task_interrupts ALTER COLUMN created_at TYPE DOUBLE PRECISION")
    if apply and not exact:
        conn.execute("ALTER TABLE standalone_task_limits ALTER COLUMN deadline TYPE DOUBLE PRECISION")
        for sid, task, old, original in readings:
            conn.execute("UPDATE standalone_task_limits SET deadline=? WHERE session_id=? AND task_key=?", (original, sid, task))
            conn.execute(
                "INSERT INTO journal_meta VALUES(?,?) ON CONFLICT DO NOTHING",
                ("legacy_deadline:" + digest([sid, task]), canonical({"stored": old, "original": original})),
            )
        if last:
            conn.execute("INSERT INTO journal_meta VALUES('chain_tip',?) ON CONFLICT DO NOTHING", (canonical([last[0], last[1]]),))
            conn.execute(f"""INSERT INTO "{core}".meta VALUES('owner_journal_head',?) ON CONFLICT DO NOTHING""", (last[1],))
        if results:
            receipts.mkdir(exist_ok=True)
            for name, sha in results.items():
                write_json(receipts / (name + ".json"), sha)
    return {"deadlines": len(readings), "results": len(results), "last_sequence": last[0] if last else 0}


def check_or_upgrade(root: Path, namespace: str, requests: list[dict], *, apply: bool = False, exact: bool = False) -> dict[str, Any]:
    """Open existing schemas only; leave an interrupted, additive upgrade resumable."""
    core = schema_name(root / "learning" / "era.db")
    journal_path = root / "journals" / hashlib.sha256(namespace.encode()).hexdigest()[:24] / "session-journal"
    journal = pg_namespace.schema_name("host_session", str(journal_path.resolve()))
    settings = pg.settings_from_env()
    raw = pg.checkout(settings)
    try:
        conn = pg.PgConnection(raw, schema=core, settings=settings)
        with conn:
            conn.execute(pg.READ_ONLY_SNAPSHOT_SQL)
            prior = conn.execute("SELECT version_num FROM alembic_version").required_row()[0] == "0001"
            if exact and prior:
                raise ValueError("exact_owner_requires_current_schema")
            require_ready(conn, prior=prior)
            # Revision 0001 is checked by require_ready before the index migration.
            # More recent owners must pass the same panel check as a normal open.
            if not prior:
                require_consistent_panels(conn.execute)
            existing = conn.execute("SELECT namespace FROM autonomy_namespace WHERE id=1").fetchone()
            if existing and existing[0] != namespace:
                raise ValueError("owner_upgrade_namespace_conflict")
            have_journal = bool(conn.execute("SELECT 1 FROM pg_namespace WHERE nspname=?", (journal,)).fetchone())
            info = {"deadlines": 0, "results": 0, "last_sequence": 0}
            if not have_journal:
                if (
                    existing
                    or requests
                    or (root / "session-binding.json").exists()
                    or (root / "result-commitments").exists()
                    or conn.execute("SELECT 1 FROM tasks LIMIT 1").fetchone()
                ):
                    raise ValueError("owner_upgrade_requires_journal")
            else:
                conn.execute(f'SET LOCAL search_path TO "{journal}"')
                info = _journal_upgrade(conn, core, root, requests, False, exact=exact)
        if apply:
            if prior:
                database._ensure_migrated(raw, core)
            require_ready(conn)
            if have_journal:
                with conn:
                    conn.execute(f'SET LOCAL search_path TO "{journal}"')
                    info = _journal_upgrade(conn, core, root, requests, True, exact=exact)
        return info
    finally:
        pg.release(raw, settings)
