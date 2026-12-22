"""Resolve competing assertions within a single, previously authorized read scope.

A journal citation establishes what was reported. Neither majority votes nor
the number of different texts establish independent provenance. The optional
evidence argument is an owner integration point, never populated from cards.
"""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass

from ..core import decision_policy, fact_binding
from ..core.fact_vocabulary import canonical_pair
from ..foundation import config
from ..foundation.runtime_io import digest, is_sha256


@dataclass(frozen=True)
class OwnerEvidence:
    """An independently checked observation of this exact claim by an authenticated root source.

    Only owner-side verification may issue these. A root identifies the original observation,
    not an intermediary author or a document hash. Times are Unix timestamps in seconds.
    """

    artifact_id: str
    version: int
    claim_sha256: str
    root_sha256: str
    observed_at: float
    valid_until: float
    observation_sha256: str | None = None
    observation_group_sha256: str | None = None


def bound(card: dict) -> dict | None:
    """Recheck a specific binding against the stored body, including a projected claim if supplied."""
    meta = json.loads(card["beacon_json"]) if card.get("beacon_json") else card.get("beacon") or {}
    if card.get("beacon") and meta.get("claim") != card["beacon"].get("claim"):
        raise ValueError("fact_metadata_mismatch")
    if "claim" not in meta:
        return None
    claim = fact_binding.bound(card, meta)
    if "claim" in card and card["claim"] != claim:
        raise ValueError("fact_projection_mismatch")
    return claim


def scope(claim: dict) -> tuple[str, tuple[str, str], str]:
    """A fact's subject, relation and period, independent of the requested answer."""
    return fact_binding.norm(claim["subject"]), canonical_pair(claim["goal"], claim["relation"]), fact_binding.norm(claim["period"])


def _assertion(claim: dict) -> tuple[str, str]:
    return claim["polarity"], fact_binding.norm(claim["value"])


def compare(left: dict, right: dict) -> str:
    """Compare two bound claims without inferring temporal succession or source independence."""
    first, second = scope(left), scope(right)
    if first[:2] != second[:2]:
        return ""
    if first != second:
        return "fact_period" if first[2] and second[2] else "fact_period_unclear"
    if _assertion(left) != _assertion(right):
        return "fact_competing"
    return "fact_repeat" if left["source_sha256"] == right["source_sha256"] else "fact_support_candidate"


def _number(value: object) -> float | None:
    if not isinstance(value, (float, int)) or isinstance(value, bool):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _signals(aid: str, prior: object, native: Mapping[str, dict] | None) -> dict:
    score = prior.get(aid) if isinstance(prior, Mapping) else prior
    fields = ("w_author", "author_coefficient", "total", "without_author", "author_delta")
    weights = (native or {}).get(aid) or {}
    return {
        "external_prior": _number(score),
        "native": {key: _number(weights.get(key)) for key in fields},
        "external_contribution_to_truth": 0,
        "native_contribution_to_truth": 0,
    }


def _latest(cards: dict[str, dict], claims: dict[str, dict], supplied: tuple[OwnerEvidence, ...], now: float) -> list[OwnerEvidence]:
    """Choose the last observation before expiry filtering, also for direct callers of resolve."""
    checked: dict[tuple[str, str], set[OwnerEvidence]] = {}
    latest: dict[tuple[str, str], float] = {}
    for proof in supplied:
        if not isinstance(proof, OwnerEvidence) or not isinstance(proof.artifact_id, str):
            continue
        aid = proof.artifact_id
        if (
            aid not in cards
            or type(proof.version) is not int
            or proof.version != cards[aid]["version"]
            or proof.claim_sha256 != digest(claims[aid])
            or not is_sha256(proof.root_sha256)
            or (proof.observation_sha256 is not None and not is_sha256(proof.observation_sha256))
            or (proof.observation_group_sha256 is not None and (not proof.observation_sha256 or not is_sha256(proof.observation_group_sha256)))
            or _number(proof.observed_at) is None
            or _number(proof.valid_until) is None
            or not 0 < proof.observed_at <= now
            or proof.valid_until <= proof.observed_at
        ):
            continue
        key = (aid, proof.root_sha256)
        if key not in latest or proof.observed_at > latest[key]:
            checked[key] = {proof}
            latest[key] = proof.observed_at
        elif proof.observed_at == latest[key]:
            # Distinct passages at the same instant remain linked, never extra votes.
            checked[key].add(proof)
    active = []
    for _, tied in sorted(checked.items()):
        if all(now < p.valid_until for p in tied):
            active.extend(sorted(tied, key=lambda p: (p.observation_sha256 or "", p.observation_group_sha256 or "", p.valid_until)))
    return active


def _lineages(active: list[OwnerEvidence], claims: dict[str, dict]) -> dict[str, frozenset[str]]:
    """Group roots linked by shared observations before deciding independence or conflict."""
    roots: dict[str, set[str]] = defaultdict(set)
    excerpts: dict[str, set[str]] = defaultdict(set)
    for proof in active:
        # Connect exact matches even when only one side has the optional
        # rendering alias. Neither key can split an existing lineage.
        for passage in (proof.observation_sha256 or claims[proof.artifact_id]["source_sha256"], proof.observation_group_sha256):
            if passage:
                roots[proof.root_sha256].add(passage)
                excerpts[passage].add(proof.root_sha256)
    groups: dict[str, frozenset[str]] = {}
    for root in roots:
        if root in groups:
            continue
        pending = {root}
        seen: set[str] = set()
        while pending:
            current = pending.pop()
            seen.add(current)
            for passage in roots[current]:
                pending.update(excerpts.pop(passage, set()) - seen)
        group = frozenset(seen)
        groups.update(dict.fromkeys(seen, group))
    return groups


def _proofs(active: list[OwnerEvidence], claims: dict[str, dict], groups: dict[str, frozenset[str]]) -> dict[str, list[OwnerEvidence]]:
    """Do not count any member of a lineage that endorses incompatible values."""
    assertions: dict[frozenset[str], set[tuple]] = defaultdict(set)
    for proof in active:
        assertions[groups[proof.root_sha256]].add(_assertion(claims[proof.artifact_id]))
    result: dict[str, list[OwnerEvidence]] = defaultdict(list)
    for proof in active:
        if len(assertions[groups[proof.root_sha256]]) == 1:
            result[proof.artifact_id].append(proof)
    return result


def _level(roots: set[frozenset[str]]) -> int:
    # A passage with ambiguous ownership cannot authenticate itself. With
    # an attributable observation it can corroborate once, regardless of copies.
    return min(2, len(roots)) if any(len(group) == 1 for group in roots) else 0


def resolve(
    candidates: list[dict],
    *,
    external_prior: float | Mapping[str, float] | None = None,
    native_reputation: Mapping[str, dict] | None = None,
    owner_evidence: tuple[OwnerEvidence, ...] = (),
    now: float | None = None,
) -> dict:
    """Compare live, revalidated records. No retrieval, authorization or state change occurs here.

    Two independent, owner-verified roots establish corroboration. One verified
    observation outweighs unverified retellings but remains attributed. Ties
    between different assertions at the same evidence level remain unresolved.
    """

    def resolution(state: str, ids: list[str], diagnostics: dict) -> dict:
        # A yes selects content at the stated evidence level only. It never
        # confirms an attributed report or authorizes delivery to a reader.
        if decision_policy.is_strict():
            return {"state": state, "ids": ids, "diagnostics": diagnostics, "decision": "yes" if ids else "no"}
        return {"state": state, "ids": ids, "diagnostics": diagnostics}

    def unavailable(reason: str) -> dict:
        return resolution("rejected" if decision_policy.is_strict() else "unknown", [], {"reason": reason})

    cards: dict[str, dict] = {}
    claims: dict[str, dict] = {}
    for card in candidates:
        aid = card.get("id")
        if (
            not isinstance(aid, str)
            or not aid
            or aid in cards
            or type(card.get("version")) is not int
            or card["version"] < 1
            or card.get("status") not in config.READABLE_ARTIFACT_STATUSES
            or card.get("retired")
        ):
            return unavailable("invalid_record_set")
        try:
            claim = bound(card)
        except (ValueError, KeyError, TypeError, AttributeError):
            return unavailable("invalid_binding")
        if not claim:
            return unavailable("unbound")
        cards[aid], claims[aid] = card, claim
    if not cards:
        return unavailable("no_records")
    scopes = {scope(c) for c in claims.values()}
    if len(scopes) != 1:
        return unavailable("mixed_scope")
    active = _latest(cards, claims, owner_evidence, time.time() if now is None else now)
    lineages = _lineages(active, claims)
    proofs = _proofs(active, claims, lineages)
    roots = {aid: {lineages[p.root_sha256] for p in records} for aid, records in proofs.items()}
    groups: dict[tuple, list[str]] = defaultdict(list)
    evidence = []
    for aid in sorted(claims):
        c = claims[aid]
        groups[_assertion(c)].append(aid)
        records = proofs.get(aid, [])
        proof = records[0] if len(records) == 1 else None
        evidence.append(
            {
                "version": cards[aid]["version"],
                "claim_sha256": digest(c),
                "assertion_sha256": digest(_assertion(c)),
                "source_sha256": c["source_sha256"],
                "root_sha256": proof.root_sha256 if proof else None,
                "origins": [
                    dict(root_sha256=p.root_sha256, observation_sha256=p.observation_sha256, observed_at=p.observed_at, valid_until=p.valid_until)
                    for p in records
                ],
                "observed_at": proof.observed_at if proof else None,
                "valid_until": proof.valid_until if proof else None,
                "registered_at": _number(cards[aid].get("created_at")),
                "signals": _signals(aid, external_prior, native_reputation),
            }
        )
    levels = {key: _level({root for aid in ids for root in roots.get(aid, [])}) for key, ids in groups.items()}
    strongest = max(levels.values())
    winners = [key for key, level in levels.items() if level == strongest]
    support = {root for group in roots.values() for root in group}
    diagnostics = {
        "scope_sha256": digest(scopes.pop()),
        "alternatives": len(groups),
        # A family of copies contributes one observation, but no uniquely attributable root.
        "independent_roots": sum(len(root) == 1 for root in support),
        "supporting_lineages": len(support),
        "evidence": evidence,
    }
    if len(winners) != 1:
        return resolution("conflict", [], {**diagnostics, "reason": "competing_evidence"})
    ids = [aid for aid in groups[winners[0]] if not strongest or aid in roots]
    state = "confirmed" if strongest == 2 else "attributed"
    return resolution(state, ids, {**diagnostics, "reason": ("reported", "single_verified_origin", "corroborated")[strongest]})
