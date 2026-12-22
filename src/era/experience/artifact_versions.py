"""Artifact version candidates with atomic panel publication and optional receipts."""

from __future__ import annotations

import json

from ..foundation import config
from ..storage import database as db
from . import fa, judges, memory, mutation_ops, operations, weights
from .beacon import has_beacon


def propose(artifact_id: str, new_body: str, author_agent_id: str, reason: str = "", operation_id: str = "", beacon: dict | None = None) -> dict:
    """Submit a new body and optional beacon as a proposed version for the existing artifact."""
    from .long_experience import LONG_THRESHOLD

    prev = memory.artifact_view(artifact_id)
    if len(new_body) > LONG_THRESHOLD or (prev and len(prev["body"]) > LONG_THRESHOLD):
        return {
            "artifact_id": artifact_id,
            "error": "large_document_requires_bounded_evolution",
            "created": False,
            "deployed": False,
            "evaluation_complete": False,
            "note": "Submit a new full document through worker report and complete FA admission",
        }
    payload: dict[str, object] = dict(artifact_id=artifact_id, new_body=new_body, author_agent_id=author_agent_id, reason=reason)
    if beacon is not None:
        from . import beacon as beacon_contract

        payload["beacon"] = beacon_contract.validate_metadata(beacon)

    def abort(saved: dict) -> dict:
        cid = saved.get("candidate_id")
        if saved.get("source_artifact_id", artifact_id) != artifact_id:
            raise RuntimeError("version abort source changed")
        mutation_ops.quarantine_artifact(cid)
        return {"artifact_id": artifact_id, "candidate_id": cid, "created": bool(cid), "panel_complete": False, "quality_accepted": None}

    return mutation_ops.run("propose_version", payload, lambda oid: _propose(payload, oid), abort, operation_id)


def _propose(payload: dict, operation_id: str) -> dict:
    artifact_id = payload["artifact_id"]
    prev = memory.artifact_view(artifact_id)
    if operations.held_out() or not prev:
        with db.atomic():
            return mutation_ops.finish(
                operation_id,
                {
                    "artifact_id": artifact_id,
                    "error": ("frozen_profile" if operations.held_out() else f"Artifact not found: {artifact_id}"),
                    "mutation_status": "not_started",
                    "evaluation_complete": False,
                    "panel_complete": False,
                    "quality_accepted": None,
                    "created": False,
                    "deployed": False,
                },
            )
    a = fa.passport_view(payload["author_agent_id"])
    author = payload["author_agent_id"] if a else config.USER_NAME
    sub_label = ""
    if prev.get("subnet_id"):
        sub_label = db.memory_rows().subnet_label(prev["subnet_id"])
    with db.atomic():
        db.ensure_author(author, a["name"] if a else config.USER_NAME, "agent" if a else "human")
        aid = memory.create_artifact(
            prev["kind"],
            prev["class_key"],
            prev["env"],
            prev["title"],
            payload["new_body"],
            prev["preconditions"],
            author,
            config.ST_NEW,
            supersedes=artifact_id,
            pre=json.loads(prev.get("pre_json") or "[]"),
            subnet=sub_label,
            source_task=prev.get("source_task_id"),
            origin=prev["origin"],
            **({"beacon": payload.get("beacon") or json.loads(prev["beacon_json"])} if payload.get("beacon") or has_beacon(prev) else {}),
        )
        db.artifact_writes().inherit_validity(aid, prev["valid_from"], prev["valid_until"])
        if operation_id:
            operations.checkpoint(operation_id, "candidate", {"candidate_id": aid, "source_artifact_id": artifact_id})
    verdicts = judges.prepare_panel(aid, journal=payload["reason"], fail_closed=True)
    with db.atomic():
        panel = judges.apply_panel(aid, verdicts)
        weights.recompute_all()
        return mutation_ops.finish(
            operation_id,
            {
                "artifact_id": artifact_id,
                "candidate_id": aid,
                "new_version": memory.artifact_view(aid),
                "panel": panel,
                "created": True,
                "quality_accepted": panel["votes_accept"] >= 2,
                "panel_complete": True,
                "mutation_status": "evaluated",
                "evaluation_complete": True,
                # Panel eligibility does not canonicalize or replace the old version.
                "deployed": False,
            },
        )
