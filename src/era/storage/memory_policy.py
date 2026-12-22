"""Persisted memory policy: defaults and the check run when the database opens.

``era.experience.policy`` re-exports these names; they live in storage so the database layer
never imports domain modules. The ``application_verifications`` table and the initial
``memory_policy`` meta row are created by the `core` schema Alembic migration, not here.
"""

from __future__ import annotations

import json

from .pg import PgConnection
from .practice_policy import VERSION

MEMORY_POLICY = {
    "schema": "era-memory-policy-v2",
    "practice": VERSION,
    "default_protocol": "addressed-v1",
    "positive": "independent_verification",
    "negative": "independent_causal_verification",
    "unknown": "unscored",
    "r4": "preserve_admitted_source_no_unearned_practice_credit",
    "condensation_min_coapplications": 3,
    "author_prior": 0.5,
}


def _require_supported(raw: str) -> None:
    saved = json.loads(raw)
    if not isinstance(saved, dict) or saved.get("schema") != MEMORY_POLICY["schema"] or saved.get("practice") != VERSION:
        raise ValueError("unsupported_memory_policy_explicit_migration_required")


def require_current(conn: PgConnection) -> None:
    """Check that the database's persisted memory policy matches the active policy."""
    row = conn.execute("SELECT value FROM meta WHERE key='memory_policy'").fetchone()
    if row is None:
        raise ValueError("memory_policy_missing")
    _require_supported(row[0])
