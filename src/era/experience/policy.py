"""Versioned product policy; historical observations are never re-certified.

Wire schema addressed-v1 is unchanged. Verification semantics are a separate,
explicit policy: an author claim cannot award credit or impose a penalty.
"""

from __future__ import annotations
from ..storage.pg import PgConnection as Connection

import json

from ..storage.practice_policy import VERSION
from ..storage.memory_policy import MEMORY_POLICY


def current() -> dict:
    """Read the stored memory policy or use the package defaults."""
    from ..storage import database as db

    value = db.owner_profile().memory_policy()
    return json.loads(value) if value is not None else dict(MEMORY_POLICY)


def receipt(conn: Connection, report_id: str, *, verdict: str, evidence_sha256: str, verifier: str, details: dict, at: float) -> None:
    """Only trusted Era verifier calls this writer; it is not an MCP tool."""
    if verdict not in ("verified", "rejected", "unscored"):
        raise ValueError("invalid_practice_verdict")
    conn.execute(
        "INSERT INTO application_verifications("
        "report_id,policy_version,verdict,evidence_sha256,verifier,"
        "receipt_json,created_at) "
        "VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(report_id) DO UPDATE SET policy_version=excluded.policy_version,"
        "verdict=excluded.verdict,evidence_sha256=excluded.evidence_sha256,"
        "verifier=excluded.verifier,receipt_json=excluded.receipt_json,created_at=excluded.created_at "
        "WHERE application_verifications.verdict='unscored'",
        (report_id, VERSION, verdict, evidence_sha256, verifier, json.dumps(details, ensure_ascii=False, sort_keys=True), at),
    )
