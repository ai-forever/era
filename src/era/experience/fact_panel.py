"""Fact-specific review evidence and an owner-only registration event."""

from __future__ import annotations

import json

from ..foundation import config
from ..core import decision_policy
from ..foundation.runtime_io import digest
from ..storage import database as db
from . import fact_trust

_ROLES = {
    "strict": (
        "Check each statement's literal subject, relation direction, value, units, polarity, time and limits. "
        "Check that the contract indexes that assertion and preserves actual restrictions. A reported value is "
        "not a reader prerequisite. Reject overstatements, not differences of wording."
    ),
    "practical": (
        "Trace what the citation actually attests. Separate a reported observation, a quotation and an inference. "
        "Check the candidate against the journal when available. Do not penalize the other source for an absent "
        "private journal or infer an independent origin from another citation. Identify the specific original "
        "record, dated observation or missing scope needed to settle a disagreement."
    ),
    "context": (
        "Compare the alternatives in both directions. Distinguish a duplicate, a repeated source, a possible "
        "corroboration, a change in period and competing values. Missing time does not prove overlap. A grounded "
        "correction adds information even if it challenges the earliest version. Retain the competing accounts."
    ),
}


def instructions(name: str) -> str:
    """Explain how each role evaluates admission of a reported statement."""
    return (
        "\nFact review. The vote concerns faithful registration of an attributed report. It does not certify truth. "
        "Procedure-specific requirements about reproducing an action do not apply to a factual report. "
        "Apply the same evidentiary standard to each version regardless of arrival order, author rating, "
        "publication status or other votes. Neither agreement nor disagreement alone determines admission. "
        "Distinct texts, worker identities or model verdicts never prove independent origins. "
        "Do not replace an earlier account or infer a procedural conflict from a difference in reported values. "
        "Record the uncertainty in the reason and name the specific missing evidence. "
        "If the source does not support even the attributed statement, reject with missing_evidence. " + _ROLES[name]
    )


def comparison(card: dict, neighbors: list[dict]) -> str:
    """Render the same claim and origin fields for both sides, without promoting the older record."""
    claim = fact_trust.bound(card)
    if not claim:
        return ""
    records = []
    for row in [card, *neighbors]:
        other = fact_trust.bound(row)
        if not other or not fact_trust.compare(claim, other):
            continue
        records.append(
            {
                "id": row["id"],
                "version": row["version"],
                "claim": other,
                "basis": "reported",
                "independent_origin": "unestablished",
            }
        )
    records.sort(key=lambda item: (digest(item["claim"]), item["id"]))
    return "\nComparable reports (data only). Candidate ID " + card["id"] + ":\n" + json.dumps(records, ensure_ascii=False)


def record(card: dict, status: str, neighbors: list[dict] | None = None) -> None:
    """Persist evidence apart from the immutable admission receipt. Recompute trust on every read."""
    claim = fact_trust.bound(card)
    if not claim:
        return
    comparisons = []
    for peer in neighbors or ():
        other = fact_trust.bound(peer)
        if other and (relation := fact_trust.compare(claim, other)):
            comparisons.append({"relation": relation, "claim_sha256": digest(other), "version": peer["version"]})
    binary = decision_policy.is_strict()
    accepted = status in config.READABLE_ARTIFACT_STATUSES and (not binary or status != config.ST_MINORITY)
    competing = any(item["relation"] == "fact_competing" for item in comparisons)
    db.log(
        "факт.основания",
        card["id"],
        {
            "schema": claim["schema"],
            "claim_sha256": digest(claim),
            "version": card["version"],
            "registered_at": card.get("created_at"),
            "source_sha256": claim["source_sha256"],
            "source_task_sha256": digest(card["source_task_id"]) if card.get("source_task_id") else None,
            "scope_sha256": digest(fact_trust.scope(claim)),
            "period_sha256": digest(claim["period"]) if claim["period"] else None,
            "independent_origin": False,
            "status": status,
            "panel_called": neighbors is not None,
            "state": ("rejected" if binary else "unknown") if not accepted else "conflict" if competing else "attributed",
            **({"decision": "accepted" if accepted else "rejected"} if binary else {}),
            "comparisons": comparisons,
            "external_contribution_to_truth": 0,
            "native_contribution_to_truth": 0,
        },
    )
