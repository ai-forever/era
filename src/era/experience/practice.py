"""Addressed-v1 practice: task outcome is never an artifact verdict.

The condition vector is diagnostic in v1. Only a complete local success or
complete local failure feeds the binary projection. Positive claims require
independent evidence verification; negative claims also require causal proof.
"""

from __future__ import annotations
from ..storage.pg import Row

from ..storage import database as db

# Imported names are re-exported: they are this module's public surface.
from .practice_core import CAUSES, PROTOCOL, InvalidApplicationReport, canonical, content_hash, digest, protocol as protocol
from .practice_evidence import _EvidenceSources, _check_evidence_refs, resolve_evidence as resolve_evidence
from .practice_stats import author_score as author_score, has_reports as has_reports, statistics as statistics, update_outcome_zone as update_outcome_zone
from .practice_verify import _verify_borrow as _verify_borrow, verify_task as verify_task


def _evidence(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list) or len(value) > 32:
        raise ValueError("bounded evidence list required")
    for item in value:
        if (
            not isinstance(item, dict)
            or set(item) != {"ref", "excerpt"}
            or not isinstance(item["ref"], str)
            or not item["ref"].strip()
            or not isinstance(item["excerpt"], str)
            or not item["excerpt"].strip()
            or len(item["ref"]) > 500
            or len(item["excerpt"]) > 4000
        ):
            raise ValueError("evidence requires bounded ref and excerpt")
    return value


def _observations(value: object, conditions: list[dict], field: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError("bounded condition observations required")
    if field == "pre_observations":
        from .beacon import identified_preconditions

        conditions = identified_preconditions(conditions)
    ids = [c.get("id") or c["fact"] for c in conditions]
    if len(ids) != len(set(ids)):
        raise ValueError("ambiguous delivered condition IDs")
    found = {}
    for index, item in enumerate(value):
        path = f"{field}[{index}]"
        if not isinstance(item, dict) or "condition_id" not in item:
            raise InvalidApplicationReport(path + ".condition_id", "missing_condition_id", "Use condition_id from the delivered application template.")
        if item["condition_id"] not in ids or item["condition_id"] in found:
            raise InvalidApplicationReport(path + ".condition_id", "invalid_condition_id", "Use a unique condition_id from this delivered card.")
        if set(item) != {"condition_id", "status", "evidence"}:
            raise InvalidApplicationReport(path, "invalid_observation_fields", "Expected condition_id, status and evidence.")
        if item["status"] not in ("met", "not_met", "unknown"):
            raise InvalidApplicationReport(path + ".status", "invalid_status", "Use met, not_met or unknown.")
        try:
            ev = _evidence(item["evidence"])
        except ValueError as err:
            raise InvalidApplicationReport(path + ".evidence", "invalid_evidence", str(err)) from err
        if item["status"] != "unknown" and not ev:
            raise InvalidApplicationReport(path + ".evidence", "missing_evidence", "Observed condition requires evidence.")
        found[item["condition_id"]] = item["status"]
    return [found.get(cid, "unknown") for cid in ids]


def validate_report(report: dict, delivered: dict) -> dict:
    """Check the delivered artifact binding and compute coverage and the unverified local result."""
    required = {"artifact_id", "version", "content_sha256", "applied", "pre_observations", "post_observations", "evidence", "mismatch_step", "cause"}
    if not isinstance(report, dict) or set(report) != required:
        raise ValueError("addressed report fields mismatch")
    if (
        report["artifact_id"] != delivered["id"]
        or type(report["version"]) is not int
        or report["version"] != delivered["version"]
        or report["content_sha256"] != delivered.get("content_sha256")
        or report["content_sha256"] != content_hash(delivered)
    ):
        raise ValueError("addressed report must bind exact delivered version/hash")
    if type(report["applied"]) is not bool or report["cause"] not in CAUSES:
        raise ValueError("invalid application state or cause")
    if not isinstance(report["mismatch_step"], str) or len(report["mismatch_step"]) > 2000:
        raise ValueError("bounded mismatch step required")
    evidence = _evidence(report["evidence"])
    contract = delivered.get("beacon") or {}
    pre = _observations(report["pre_observations"], contract.get("pre", []), "pre_observations")
    post = _observations(report["post_observations"], contract.get("post", []), "post_observations")
    if not post:
        raise ValueError("delivered artifact has no accepted post contract")
    known = sum(s != "unknown" for s in post)
    coverage = known / len(post)
    fraction = sum(s == "met" for s in post) / known if known else None
    result, verification = "unknown", "unscored"
    if not report["applied"]:
        if report["pre_observations"] or report["post_observations"]:
            raise ValueError("unused material cannot claim observations")
        result = "unused"
    elif not evidence:
        raise ValueError("applied material requires addressed evidence")
    elif all(s == "met" for s in pre) and coverage == 1:
        if all(s == "met" for s in post) and report["cause"] == "none":
            result, verification = "success", "claimed"
        elif all(s == "not_met" for s in post) and report["cause"] in ("artifact_rule", "outdated_knowledge"):
            if not report["mismatch_step"].strip():
                raise ValueError("negative attribution requires mismatch step")
            result, verification = "failure", "claimed"
        elif any(s == "met" for s in post) and any(s == "not_met" for s in post):
            result = "partial"  # Vector is visible; fractional weight is a separate policy.
    return {"result": result, "verification": verification, "coverage": coverage, "fulfilled_fraction": fraction}


def validate_reports(reports: list[dict], artifacts: list[dict], *, captured: str | list[dict] | None = None) -> list[tuple[dict, dict]]:
    """Validate unique application reports against the exact delivered versions and optional captured evidence."""
    if not isinstance(reports, list) or len(reports) > 100:
        raise InvalidApplicationReport("application_reports", "invalid_list", "Expected a list of up to 100 reports.")
    delivered = {a["id"]: a for a in artifacts}
    sources = _EvidenceSources(captured) if captured is not None else None
    validated, seen = [], set()
    for index, report in enumerate(reports):
        aid = report.get("artifact_id") if isinstance(report, dict) else None
        path = f"application_reports[{index}]"
        if not isinstance(aid, str) or aid not in delivered or aid in seen:
            raise InvalidApplicationReport(path + ".artifact_id", "unknown_or_duplicate", "Report for duplicate or undelivered artifact.")
        seen.add(aid)
        try:
            decision = validate_report(report, delivered[aid])
            _check_evidence_refs(report, sources)
        except InvalidApplicationReport as err:
            raise InvalidApplicationReport(path + "." + err.field, err.code, err.detail) from err
        except (ValueError, TypeError) as err:
            raise InvalidApplicationReport(path, "invalid_report", str(err)) from err
        validated.append((report, decision))
    return validated


def record_reports(borrow: dict | Row, reports: list[dict], *, learn: bool) -> dict:
    """Persist per-artifact application reports and preserve the original result on exact replay."""
    from . import borrows, operations

    delivery = borrows.application_delivery(borrow["id"])
    if delivery.get("practice_protocol") != PROTOCOL:
        raise ValueError("addressed report requires addressed delivery")
    delivered = {a["id"]: a for a in delivery["artifacts"]}
    validated = validate_reports(reports, delivery["artifacts"])
    seen = {report["artifact_id"] for report, _ in validated}
    store = db.practice_records()
    learning = bool(learn and borrow["learning_allowed"] and not operations.held_out())
    for report, decision in validated:
        rid = "arp_" + digest([borrow["id"], report["artifact_id"]])[:32]
        raw = canonical(report)
        old = store.report_digest(rid)
        if old:
            if old["report_sha256"] != digest(report):
                raise ValueError("addressed report replay payload conflict")
            continue
        store.add_report(
            rid,
            borrow["id"],
            report["artifact_id"],
            report["version"],
            report["content_sha256"],
            borrow["agent_id"],
            PROTOCOL,
            raw,
            digest(report),
            decision["result"],
            decision["coverage"],
            decision["fulfilled_fraction"],
            decision["verification"],
            "",
            int(learning),
            db.now(),
        )
        from . import lifecycle

        lifecycle.record_application(rid, borrow["id"], delivered[report["artifact_id"]], report, learn=learning)
    return {
        "protocol": PROTOCOL,
        "reports": [dict(r) for r in store.report_summaries(borrow["id"])],
        "unreported_ids": sorted(set(delivered) - seen),
        "task_outcome_used_for_attribution": False,
    }
