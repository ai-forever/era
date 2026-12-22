"""Public publication decisions derived from a recorded task result and its native admission."""

from typing import Literal, NotRequired, TypedDict
from ..foundation import config


class PendingReport(TypedDict):
    """An interview turn that still needs evidence before a task result exists."""

    state: Literal["clarification_required"]
    publication_dispatched: Literal[False]
    clarification_id: str
    context_id: str
    round: int
    questions: list[dict]
    admitted: list[dict]
    instructions: str
    unresolved: NotRequired[list]
    fact_states: NotRequired[list[dict]]


class VersionRef(TypedDict):
    id: str
    version: int


class EventRef(TypedDict):
    event_id: str
    seq: int
    sha256: str


class Artifact(VersionRef):
    status: NotRequired[str]
    retired: NotRequired[bool]


class Panel(TypedDict, total=False):
    artifact_id: str
    votes_accept: int
    document_gate_rejected: bool
    novelty: str
    panel_called: bool


class Skipped(TypedDict, total=False):
    reason: str
    index: int
    artifact_id: str
    novelty: str
    panel_called: bool
    votes_accept: int


class NativePublication(TypedDict, total=False):
    verification: dict[str, object] | None
    artifact: Artifact
    artifacts: list[Artifact]
    panel: Panel
    panels: list[Panel]
    admissions: list[Panel]
    skipped_experiences: list[Skipped]
    learning_applied: bool


class Candidate(Skipped):
    decision: str
    id: NotRequired[str]
    version: NotRequired[int]
    status: NotRequired[str | None]


class PublicationReceipt(TypedDict):
    application_verification: NotRequired[dict[str, object]]
    report_recorded: bool
    report_receipt: EventRef
    publication_requested: bool
    decision: str
    reason: str | None
    accepted_versions: list[VersionRef]
    candidates: list[Candidate]


def version_decisions(publication: NativePublication) -> list[Candidate]:
    """Project the immutable publication response, never the current mutable card state."""
    versions = publication.get("artifacts", [])
    if "artifact" in publication and publication["artifact"]:
        versions = [*versions, publication["artifact"]]
    panels = {p["artifact_id"]: p for p in [*publication.get("panels", []), *publication.get("admissions", [])] if p and p.get("artifact_id")}
    if (publication.get("panel") or {}).get("artifact_id"):
        panel = publication["panel"]
        panels[panel["artifact_id"]] = panel
    results: list[Candidate] = []
    for version in versions:
        if not version:
            continue
        aid, status = version["id"], version.get("status")
        panel = panels.get(aid, Panel())
        if version.get("retired") or status == config.ST_QUARANTINE:
            decision, reason = "held", "version_unavailable"
        elif status in (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON):
            decision, reason = "accepted", "version_admitted"
        elif status == config.ST_MINORITY:
            decision, reason = "minority", "minority_channel"
        elif status == config.ST_REJECTED:
            decision = "rejected"
            reason = "document_admission_rejected" if panel.get("document_gate_rejected") else "panel_rejected"
        else:
            decision, reason = "held", "no_final_admission"
        row: Candidate = {"id": aid, "version": version["version"], "status": status, "decision": decision, "reason": reason}
        if type(panel.get("votes_accept")) is int:
            row["votes_accept"] = panel["votes_accept"]
        if panel.get("novelty") in ("new", "related") and type(panel.get("panel_called")) is bool:
            row["novelty"] = panel["novelty"]
            row["panel_called"] = panel["panel_called"]
        results.append(row)
    for item in publication.get("skipped_experiences", []):
        skipped: Candidate = {"decision": "skipped"}
        if "reason" in item:
            skipped["reason"] = item["reason"]
        if "index" in item:
            skipped["index"] = item["index"]
        if "artifact_id" in item:
            skipped["artifact_id"] = item["artifact_id"]
        if item.get("novelty") == "related" and item.get("panel_called") is True:
            skipped["novelty"] = "related"
            skipped["panel_called"] = True
            if type(item.get("votes_accept")) is int:
                skipped["votes_accept"] = item["votes_accept"]
        results.append(skipped)
    return results


def application_summary(verification: dict[str, object], reason: str | None = None) -> dict[str, object]:
    """Project per-version outcomes without the private journal, model prose or audit material."""
    summary: dict[str, object] = {k: verification[k] for k in ("status", "reason", "verified", "learning_applied") if k in verification}
    if verification.get("reason") == "no_pending_local_reports":
        summary["status"] = "not_claimed"
    if not summary:
        summary = {"status": "not_evaluated", "reason": reason or "no_assessment_recorded"}
    pending = verification.get("pending_artifact_ids")
    if isinstance(pending, list):
        summary["pending_artifact_ids"] = [aid for aid in pending if isinstance(aid, str)]
    # Older immutable results only have the credited artifact_assessments projection.
    assessments = verification.get("local_assessments") or verification.get("artifact_assessments")
    if isinstance(assessments, list):
        fields = ("borrow_id", "artifact_id", "artifact_version", "verdict", "status", "effect", "reason_code", "learning_applied")
        summary["assessments"] = [{k: entry[k] for k in fields if k in entry} for entry in assessments if isinstance(entry, dict)]
    return summary


def report_receipt(
    event: EventRef, publication: NativePublication | Literal["held", "not_requested"] | None, *, requested: bool, outcome: str | None
) -> PublicationReceipt:
    """Return the original event and the admission of each candidate, safe for replay."""
    rows: list[Candidate] = []
    reason: str | None
    if not requested:
        decision, reason = "not_requested", "report_only"
    elif publication == "held":
        if outcome is None:
            raise ValueError("held_report_outcome_required")
        decision, reason = "held", "outcome_" + outcome
    elif isinstance(publication, dict):
        rows = version_decisions(publication)
        dispositions = {r["decision"] for r in rows}
        if len(dispositions) == 1:
            decision = next(iter(dispositions))
            reasons = {r.get("reason") for r in rows}
            reason = next(iter(reasons)) if len(reasons) == 1 else "see_candidates"
        elif dispositions:
            decision, reason = "mixed", "see_candidates"
        elif publication.get("learning_applied") is False:
            decision, reason = "held", "learning_not_applied"
        else:
            decision, reason = "no_new_version", "no_version_in_publication"
    else:
        raise ValueError("publication_receipt_missing")
    verification = (publication.get("verification") if isinstance(publication, dict) else None) or {}
    return {
        "application_verification": application_summary(verification, reason),
        "report_recorded": True,
        "report_receipt": {"event_id": event["event_id"], "seq": event["seq"], "sha256": event["sha256"]},
        "publication_requested": requested,
        "decision": decision,
        "reason": reason,
        "accepted_versions": [{"id": r["id"], "version": r["version"]} for r in rows if r["decision"] == "accepted"],
        "candidates": rows,
    }
