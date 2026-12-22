"""Staged upload of a large experience document in bounded, hash-chained parts."""

from __future__ import annotations

import json
import re

from ..storage import database as db
from . import long_experience


def write_part(agent_id: str, task_id: str, document_id: str, part_index: int, text: str, final: bool = False) -> dict:
    """Append exactly the next part; identical retries never append twice."""
    if not isinstance(document_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", document_id):
        raise ValueError("invalid_document_id")
    if type(part_index) is not int or part_index < 0 or type(final) is not bool:
        raise ValueError("invalid_experience_part")
    if not isinstance(text, str) or not text or len(text) > long_experience.PART_CHARS:
        raise ValueError("experience_part_character_budget_exceeded")
    raw_sha = long_experience.digest(text)
    with db.atomic():
        store = db.long_experience_records()
        long_experience._owner(agent_id, task_id, write=True)
        row = store.upload_by_document(agent_id, task_id, document_id)
        if row:
            if row["complete"] == -1:
                raise ValueError("experience_upload_cancelled")
            old = store.part(row["id"], part_index)
            if old:
                if (old["raw_sha256"], old["raw_chars"], bool(old["final"])) != (raw_sha, len(text), final):
                    raise ValueError("experience_part_replay_conflict")
                return long_experience._receipt(row, old)
            if row["complete"]:
                raise ValueError("experience_document_already_complete")
        counts = store.upload_usage(agent_id, task_id)
        if counts is None:
            raise RuntimeError("experience_upload_usage_missing")
        if row is None:
            if part_index != 0:
                raise ValueError("experience_part_gap")
            if counts[0] >= long_experience.MAX_DOCUMENTS:
                raise ValueError("too_many_experience_documents")
            uid = db.new_id("exp")
            store.create_upload(uid, agent_id, task_id, document_id, db.now())
            row = store.upload(uid)
            if row is None:
                raise RuntimeError("experience_upload_missing")
        if counts[1] + len(text) > long_experience.MAX_REPORT_CHARS or row["raw_chars"] + len(text) > long_experience.MAX_DOCUMENT_CHARS:
            raise ValueError("experience_character_budget_exceeded")
        count = store.part_count(row["id"])
        if count is None:
            raise RuntimeError("experience_part_count_missing")
        if part_index != count[0]:
            raise ValueError("experience_part_gap")
        store.append_part(row["id"], part_index, len(text), raw_sha, text, int(final))
        store.add_chars(len(text), row["id"])
        if final:
            parts = store.parts(row["id"])
            body = long_experience.sanitize_document("".join(p["text"] for p in parts))
            if not body.strip():
                raise ValueError("empty_experience_document")
            # Whole-source redaction catches credentials split over writes.
            # Erase staging texts once assembled; raw receipts are hashes only.
            store.clear_part_text(row["id"])
            manifest = long_experience.digest(json.dumps([[p["part_index"], p["raw_chars"], p["raw_sha256"]] for p in parts], separators=(",", ":")))
            store.complete(body, long_experience.digest(body), manifest, len(parts), row["id"])
        row = store.upload(row["id"])
        if row is None:
            raise RuntimeError("experience_upload_missing")
        part = store.part(row["id"], part_index)
        if part is None:
            raise RuntimeError("experience_part_missing")
        return long_experience._receipt(row, part)


def cancel_upload(agent_id: str, task_id: str, document_id: str) -> dict:
    """Cancel an owned draft. Keep part hashes, cumulative usage and a tombstone."""
    with db.atomic():
        store = db.long_experience_records()
        long_experience._owner(agent_id, task_id, write=True)
        row = store.cancel_state(agent_id, task_id, document_id)
        if row is None or row["complete"] == 1:
            raise ValueError("owned_incomplete_document_required")
        if row["complete"] == 0:
            store.clear_part_text(row["id"])
            store.cancel(row["id"])
            db.log("experience.cancelled", row["id"], {"document_id": document_id, "task_id": task_id})
        return {"status": "cancelled", "document_id": document_id, "experience_id": row["id"]}


def completed_documents(agent_id: str, task_id: str) -> list[dict]:
    """Collect completed uploads for this agent and task after checking the final part receipt."""
    with db.WRITE_LOCK:
        long_experience._owner(agent_id, task_id)
        rows = db.long_experience_records().task_uploads(agent_id, task_id)
        out = []
        for row in rows:
            if row["complete"] != 1:
                continue
            if long_experience.digest(row["body"]) != row["sha256"]:
                raise ValueError("experience_document_digest_mismatch")
            last = db.long_experience_records().last_part(row["id"])
            if last is None:
                raise RuntimeError("experience_part_missing")
            receipt = long_experience._receipt(row, last)
            out.append({**receipt, "text": row["body"], "chars": len(row["body"]), "sha256": row["sha256"]})
        return out


def collect_report(agent_id: str, task_id: str, experience_ids: list[str] | None = None) -> list[str]:
    """Return completed document texts, preserving the requested order when IDs are supplied."""
    docs = {d["experience_id"]: d for d in completed_documents(agent_id, task_id)}
    if experience_ids is None:
        return [d["text"] for d in docs.values()]
    if (
        not isinstance(experience_ids, list)
        or len(experience_ids) > long_experience.MAX_DOCUMENTS
        or any(not isinstance(i, str) for i in experience_ids)
        or len(set(experience_ids)) != len(experience_ids)
    ):
        raise ValueError("invalid_experience_ids")
    if any(i not in docs for i in experience_ids):
        raise PermissionError("experience_not_complete_or_not_owned")
    return [docs[i]["text"] for i in experience_ids]
