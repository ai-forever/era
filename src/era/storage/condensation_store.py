"""Persist ownership of an exact source pair before dispatching its condensation."""

from __future__ import annotations

import json

from era.storage import database as db


def claim_group(pair_digest: str, input_digest: str, operation_id: str) -> bool:
    """Reserve a pair across manual and background stages, including process restarts.

    An unresolved earlier stage keeps its reservation. Once it finishes, new
    evidence or a different reviewed policy allows another evaluation.
    """
    key = "condensation_pair:" + pair_digest
    with db.atomic() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (key,))
        prior = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if prior is not None:
            owner, previous_input = json.loads(prior[0])
            if previous_input == input_digest:
                return False
            row = conn.execute("SELECT state FROM operations WHERE id=?", (owner,)).fetchone()
            if row is None or row[0] != "completed":
                return False
        conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps([operation_id, input_digest]))
        )
        return True


def assert_group_owner(pair_digest: str, input_digest: str, operation_id: str) -> None:
    """Check exclusive ownership in the same transaction that publishes the skill."""
    row = db.connect().execute("SELECT value FROM meta WHERE key=? FOR UPDATE", ("condensation_pair:" + pair_digest,)).fetchone()
    if not row or json.loads(row[0]) != [operation_id, input_digest]:
        raise ValueError("condensation_claim_changed")
