"""Owner-only, time-bounded attestations for exact claims and their original journal spans.

An operator or trusted connector verifies the observation and its lineage before
calling register. Neither a worker report nor an FA judgement can mint a proof.
The network protocol deliberately exposes no registration or revocation action.
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

from ..core import fact_binding
from ..experience.fact_trust import OwnerEvidence
from ..foundation.runtime_io import digest, is_sha256

if TYPE_CHECKING:
    from .recall_advice import _RecallOwner
    from ..storage.pg import PgConnection


def initialize(db: PgConnection) -> None:
    """Create the owner ledger alongside the network publication receipts."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS network_fact_origins (
            binding TEXT NOT NULL, root_hash TEXT NOT NULL, observation_hash TEXT NOT NULL,
            observed_at DOUBLE PRECISION NOT NULL, valid_until DOUBLE PRECISION NOT NULL,
            withdrawn_at DOUBLE PRECISION, PRIMARY KEY(binding,root_hash,observed_at)
        )"""
    )
    # Keep the original, punctuation-sensitive ledger intact. This is only
    # a dictionary of normalized rendering aliases. It carries no authority.
    db.execute(
        """CREATE TABLE IF NOT EXISTS network_fact_observation_groups (
            observation_hash TEXT PRIMARY KEY, group_hash TEXT NOT NULL
        )"""
    )


def _binding(network: _RecallOwner, statement: str, quote: str) -> str:
    return digest(["owner-fact-v1", network.namespace, network.sid, statement, quote])


def _fingerprints(evidence: str) -> tuple[str, str]:
    """Keep punctuation in the observation hash. Ignore final sentence marks only for copy detection."""
    wording = fact_binding.norm(evidence)
    return digest(wording), digest(wording.rstrip(" .!…。！") or wording)


def _finite(value: float) -> bool:
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def _check(network: _RecallOwner, statement: str, quote: str, root: str) -> str:
    if (
        not isinstance(statement, str)
        or not statement.strip()
        or len(statement) > 4096
        or len(statement.splitlines()) != 1
        or not isinstance(quote, str)
        or not quote.strip()
        or not 4 <= len(quote) <= 512
        or not is_sha256(root)
    ):
        raise ValueError("invalid_fact_origin")
    if network.db.in_transaction:
        raise RuntimeError("fact_origin_requires_own_transaction")
    return _binding(network, statement, quote)


def register(
    network: _RecallOwner,
    statement: str,
    quote: str,
    *,
    root_sha256: str,
    observed_at: float,
    valid_until: float,
    observation: str | None = None,
) -> list[dict]:
    """Record a checked original observation, then revisit pending proposals after commit.

    A root identifies the original observation lineage, never a document or author ID.
    Supplying observation binds a separate inspected passage to the same proposition.
    Repeated text cannot supply independent support even under distinct root labels.
    """
    binding = _check(network, statement, quote, root_sha256)
    evidence = quote if observation is None else observation
    if (
        not isinstance(evidence, str)
        or not evidence.strip()
        or not _finite(observed_at)
        or not _finite(valid_until)
        or not 0 < observed_at <= time.time() < valid_until
    ):
        raise ValueError("invalid_fact_origin")
    fingerprint, group = _fingerprints(evidence)
    with network.db as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtext(?),hashtext(?))", (binding, root_sha256))
        prior = db.execute(
            """SELECT observation_hash,observed_at,valid_until,withdrawn_at FROM network_fact_origins
               WHERE binding=? AND root_hash=? ORDER BY observed_at DESC LIMIT 1""",
            (binding, root_sha256),
        ).fetchone()
        if prior and observed_at <= prior["observed_at"]:
            if (
                prior["withdrawn_at"] is not None
                or prior["observed_at"] != observed_at
                or prior["observation_hash"] != fingerprint
                or prior["valid_until"] != valid_until
            ):
                raise ValueError("stale_fact_origin")
        else:
            if prior and prior["withdrawn_at"] is not None and observed_at <= prior["withdrawn_at"]:
                raise ValueError("stale_fact_origin")
            db.execute(
                """INSERT INTO network_fact_origins
                   (binding,root_hash,observation_hash,observed_at,valid_until)
                   VALUES (?,?,?,?,?)""",
                (binding, root_sha256, fingerprint, float(observed_at), float(valid_until)),
            )
        if fingerprint != group:
            db.execute(
                """INSERT INTO network_fact_observation_groups (observation_hash,group_hash)
                   VALUES (?,?) ON CONFLICT (observation_hash) DO NOTHING""",
                (fingerprint, group),
            )
    from .fact_pending import recheck

    return recheck(network, statement, quote)


def withdraw(network: _RecallOwner, statement: str, quote: str, *, root_sha256: str) -> bool:
    """Retire all existing attestations from one root for this exact scoped binding."""
    binding = _check(network, statement, quote, root_sha256)
    with network.db as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtext(?),hashtext(?))", (binding, root_sha256))
        changed = db.execute(
            """UPDATE network_fact_origins SET withdrawn_at=?
               WHERE binding=? AND root_hash=? AND withdrawn_at IS NULL RETURNING root_hash""",
            (time.time(), binding, root_sha256),
        ).fetchone()
    return changed is not None


def project(network: _RecallOwner, db: PgConnection, requests: dict[str, tuple[str, str]]) -> dict[str, list[dict]]:
    """Fetch all live bindings in one snapshot. Keep every lineage behind a repeated observation."""
    bindings = {key: _binding(network, *pair) for key, pair in requests.items()}
    if not bindings:
        return {}
    rows = db.execute(
        """SELECT latest.*, g.group_hash FROM (
               SELECT DISTINCT ON (binding,root_hash) binding,root_hash,observation_hash,observed_at,valid_until,withdrawn_at
               FROM network_fact_origins WHERE binding=ANY(?) ORDER BY binding,root_hash,observed_at DESC
           ) AS latest LEFT JOIN network_fact_observation_groups g USING (observation_hash)
           ORDER BY latest.binding,latest.root_hash""",
        (sorted(set(bindings.values())),),
    ).fetchall()
    # Filter only after latest-per-root selection, so old proofs cannot revive.
    now = time.time()
    origins: dict[str, dict[str, dict]] = {}
    # For older ledger entries recover only aliases we can verify by exact
    # digest against supplied text. Never reconstruct arbitrary observations.
    texts = {binding: requests[key] for key, binding in bindings.items()}
    known: dict[str, dict[str, str]] = {}
    for row in rows:
        fingerprint = row["observation_hash"]
        key = row["group_hash"]
        binding = row["binding"]
        if key is None:
            if binding not in known:
                known[binding] = dict(_fingerprints(text) for text in texts[binding])
            key = known[binding].get(fingerprint, fingerprint)
        if (
            row["withdrawn_at"] is not None
            or not is_sha256(fingerprint)
            or not is_sha256(key)
            or not is_sha256(row["root_hash"])
            or not _finite(row["valid_until"])
            or not 0 < row["observed_at"] <= now < row["valid_until"]
        ):
            continue
        proof = dict(root_sha256=row["root_hash"], observation_sha256=fingerprint, observed_at=row["observed_at"], valid_until=row["valid_until"])
        if key != fingerprint:
            proof["observation_group_sha256"] = key
        passages = origins.setdefault(binding, {})
        if key in passages:
            passages[key].setdefault("copies", []).append(proof)
        else:
            passages[key] = proof
    return {key: list(origins.get(binding, {}).values()) for key, binding in bindings.items()}


def for_statement(network: _RecallOwner, statement: str, quote: str) -> list[dict]:
    """Count each passage once during intake, retaining its exact lineage ties for conflict checks."""
    if not isinstance(statement, str) or not isinstance(quote, str) or not statement.strip() or not quote.strip():
        return []
    return project(network, network.db, {"one": (statement, quote)})["one"]


def checked(cards: list[dict]) -> tuple[OwnerEvidence, ...]:
    """Bind the owner ledger projection to the material actually being read."""
    proofs = []
    for c in cards:
        claim_hash = digest(c["claim"])
        for item in c["origins"]:
            row = dict(item)
            copies = row.pop("copies", [])
            for entry in (row, *copies):
                proofs.append(OwnerEvidence(c["id"], c["version"], claim_hash, **entry))
    return tuple(proofs)
