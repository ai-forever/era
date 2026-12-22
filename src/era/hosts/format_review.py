"""Offline owner review of one pinned address. No credentials, storage or publication.

Pass two address dictionaries, not raw requests, live cards or signed manifests.
The calling owner tool authenticates the reviewer and retains the review digest.
Only a detached draft is returned. Normal version review is required to deploy it.
"""

from __future__ import annotations

from copy import deepcopy
import re

from ..experience.beacon_addressing import resolve_address
from ..foundation.runtime_io import digest

# Full-string allowlist, not a parser for arbitrary natural language. The owner
# must still check that the source requires an unconditional output format.
_SIMPLE = re.compile(r"(save as )?(csv|json|tsv|xml|pdf)", re.IGNORECASE | re.ASCII)


def _address(value: dict) -> dict:
    if (
        not isinstance(value, dict)
        or set(value) != {"goal", "relation", "constraints"}
        or any(not isinstance(value[k], str) or not value[k].strip() for k in ("goal", "relation"))
        or not isinstance(value["constraints"], list)
        or any(not isinstance(term, str) or not term.strip() for term in value["constraints"])
    ):
        raise ValueError("plain_format_address_required")
    return deepcopy(value)


def _comparison(stored: dict, query: dict, card_id: str) -> dict:
    result = resolve_address({**query, "encoding_evidence": {"schema": "beacon-situation-encoding-v4"}}, {card_id: {"address": stored}})
    return {"state": result["state"], "matched": card_id in result["artifact_ids"], "missing_constraints": result["missing_distinguishers"]}


def _reason(before: dict, after: dict) -> str:
    if any(before[k] != after[k] for k in ("goal", "relation")):
        return "action_or_relation_changed"
    if before == after:
        return "unchanged"
    if len(before["constraints"]) != 1 or len(after["constraints"]) != 1:
        return "compound_or_missing_constraints"
    left, right = (_SIMPLE.fullmatch(a["constraints"][0]) for a in (before, after))
    if not left or not right:
        return "qualified_prohibited_conditional_or_unknown_format"
    if left[2].lower() != right[2].lower():
        return "different_formats"
    if bool(left[1]) == bool(right[1]):
        return "not_a_long_short_pair"
    return "exact_format_alias"


def review_format(source: dict, target: dict, *, card_id: str, version: int) -> dict:
    """Compare old storage with a new request and the reverse, using the existing v4 resolver."""
    if not isinstance(card_id, str) or not card_id.strip() or type(version) is not int or version < 1:
        raise ValueError("pinned_format_version_required")
    before, after = _address(source), _address(target)
    reason = _reason(before, after)
    plan = {
        "schema": "era-format-review-v1",
        "card_id": card_id,
        "version": version,
        "source": before,
        "target": after,
        "reason": reason,
        "old_storage_new_request": _comparison(before, after, card_id),
        "new_storage_old_request": _comparison(after, before, card_id),
        "decision": "needs_owner_confirmation" if reason == "exact_format_alias" else "unchanged" if reason == "unchanged" else "manual_review_only",
    }
    return {**plan, "review_sha256": digest(plan)}


def approve_copy(
    source: dict,
    review: dict,
    *,
    card_id: str,
    version: int,
    owner: str,
    approved_review_sha256: str,
    confirmed_unconditional_output: bool,
) -> dict:
    """Record an explicit, externally authenticated owner decision for this exact input only."""
    if not isinstance(owner, str) or not owner.strip() or confirmed_unconditional_output is not True:
        raise ValueError("owner_must_confirm_unconditional_output")
    plan = review_format(source, review["target"], card_id=card_id, version=version)
    if review != plan or approved_review_sha256 != plan["review_sha256"]:
        raise ValueError("format_review_changed")
    if plan["reason"] != "exact_format_alias":
        raise ValueError("format_review_manual_only")
    receipt = {"schema": "era-format-draft-v1", "owner": owner, "decision": "approved_copy_only", "review": plan}
    return {"draft": deepcopy(plan["target"]), "receipt": receipt, "receipt_sha256": digest(receipt)}


def restore_copy(draft: dict, receipt: dict, *, expected_receipt_sha256: str) -> dict:
    """Restore the exact prior spelling only from a retained, pinned receipt and unmodified draft."""
    if receipt.get("schema") != "era-format-draft-v1" or receipt.get("decision") != "approved_copy_only" or digest(receipt) != expected_receipt_sha256:
        raise ValueError("format_receipt_changed")
    plan = receipt["review"]
    current = review_format(plan["source"], draft, card_id=plan["card_id"], version=plan["version"])
    if plan != current or current["reason"] != "exact_format_alias":
        raise ValueError("format_draft_changed")
    return deepcopy(current["source"])
