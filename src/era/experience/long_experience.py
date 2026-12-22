"""Bounded transport, complete admission and paged delivery of large experience.

Offsets are Python Unicode character offsets, never UTF-8 byte offsets. The
full sanitized source remains the artifact; a preview is only a read pointer.
"""

from __future__ import annotations

from ..storage.long_experience_records import LongExperienceRecords

import hashlib
import json
import re
from collections import Counter, deque
from functools import lru_cache

from ..storage import database as db
from . import operations

from collections.abc import Sequence, Iterator
from ..storage.pg import Row


# Re-exported: the document tables are part of this module's public surface.
from ..foundation.runtime_io import is_sha256

MAX_DOCUMENT_CHARS = 1_000_000
MAX_REPORT_CHARS = 2_000_000
MAX_DOCUMENTS = 5
PART_CHARS = 12_000
LONG_THRESHOLD = 12_000
PREVIEW_CHARS = 2_400


def digest(text: str) -> str:
    """Hash the UTF-8 bytes used to bind each document and section."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sanitize_document(raw_text: str) -> str:
    """Canonical whole-source redaction, including cross-part credentials.

    Unfinished uploads are private LOCAL RAW staging. They are never sent to
    FA or memory. Completed uploads retain only sanitized text and raw hashes.
    """
    return operations.safe(raw_text)


def _owner(agent_id: str, task_id: str, *, write: bool = False) -> Row:
    store = db.long_experience_records()
    a = store.owner_status(agent_id)
    t = store.task(task_id)
    if not a or a["status"] not in ("активен", "служебный") or not t or t["agent_id"] != agent_id:
        raise PermissionError("experience_task_owner_mismatch")
    if write and (operations.held_out() or not t["learning_allowed"]):
        raise PermissionError("experience_upload_learning_disabled")
    if write and t["status"] == "закрыта":
        raise PermissionError("experience_task_closed")
    return t


def _receipt(row: Row | dict, part: Row | dict) -> dict:
    store = db.long_experience_records()
    hashes = [[p["part_index"], p["raw_chars"], p["raw_sha256"]] for p in store.parts(row["id"])]
    manifest = digest(json.dumps(hashes, separators=(",", ":")))
    if row["complete"] and (row["part_count"] != len(hashes) or row["raw_manifest_sha256"] != manifest):
        raise ValueError("experience_parts_manifest_mismatch")
    return {
        "experience_id": row["id"],
        "document_id": row["document_id"],
        "part_index": part["part_index"],
        "chars": part["raw_chars"],
        "sha256": part["raw_sha256"],
        "complete": bool(row["complete"]),
        "document_chars": len(row["body"]) if row["complete"] else None,
        "document_sha256": row["sha256"] if row["complete"] else None,
        "raw_parts_manifest_sha256": manifest,
    }


def chunks(text: str) -> list[dict]:
    """Index fixed-size character ranges with their first heading and content digest."""
    out = []
    for start in range(0, len(text), PART_CHARS):
        body = text[start : start + PART_CHARS]
        heading = next((line.lstrip("# ").strip() for line in body.splitlines() if line.strip()), "")
        out.append({"start": start, "end": start + len(body), "title": heading[:100], "sha256": digest(body)})
    return out


def register_document(artifact_id: str, sections: list[dict], admission: dict) -> None:
    """Stage section metadata and admission evidence in the artifact owner's transaction."""
    store = db.long_experience_records()
    row = store.artifact_body(artifact_id)
    if row is None:
        raise ValueError("experience_artifact_missing")
    store.register(
        artifact_id, row["version"], len(row["body"]), digest(row["body"]), json.dumps(sections, ensure_ascii=False), json.dumps(admission, ensure_ascii=False)
    )


def _check_document(body: str, expected_digest: str, section_index: tuple[tuple[int, int, str, str], ...]) -> None:
    # Key on the actual immutable content, not just an ID or a write counter.
    if digest(body) != expected_digest:
        raise ValueError("experience_artifact_digest_mismatch")
    if section_index != tuple((s["start"], s["end"], s["sha256"], s["title"]) for s in chunks(body)):
        raise ValueError("experience_section_digest_mismatch")


_verify_document = lru_cache(maxsize=2)(_check_document)


def _document(artifact: dict) -> dict:
    store = db.long_experience_records()
    row = store.document(artifact["id"])
    if not row or row["version"] != artifact["version"] or row["chars"] != len(artifact["body"]):
        raise ValueError("experience_artifact_digest_mismatch")
    sections = json.loads(row["sections_json"])
    _verify_document(artifact["body"], row["sha256"], tuple((s["start"], s["end"], s["sha256"], s.get("title")) for s in sections))
    info = {"chars": row["chars"], "sha256": row["sha256"], "chunk_chars": PART_CHARS, "sections": sections}
    info["section_index_sha256"] = digest(row["sections_json"])
    return info


def _preview_offset(text: str, terms: Sequence[str], width: int) -> int:
    """Choose the window covering most distinct terms; ties favour rarer terms."""
    from unicodedata import normalize

    wanted = set(terms)
    if not wanted:
        return 0

    def hits() -> Iterator[tuple[int, int, str]]:
        for match in re.finditer(r"(?:[^\W_]|[\u0300-\u036f])+", text):
            token = normalize("NFC", match.group()).casefold()
            if token in wanted and match.end() - match.start() <= width:
                yield match.start(), match.end(), token

    frequencies = Counter(term for _, _, term in hits())
    window: deque[tuple[int, str]] = deque()
    best_start, best_score = 0, (0, 0.0)
    counts: Counter[str] = Counter()
    rarity = 0.0
    for start, end, term in hits():
        window.append((start, term))
        if not counts[term]:
            rarity += 1 / frequencies[term]
        counts[term] += 1
        while end - window[0][0] > width:
            _, dropped = window.popleft()
            counts[dropped] -= 1
            if not counts[dropped]:
                del counts[dropped]
                rarity -= 1 / frequencies[dropped]
        score = (len(counts), round(rarity, 12))
        if score > best_score:
            best_score = score
            best_start = max(0, end - width, window[0][0] - width // 4)
    return best_start


def preview(artifact: dict, query: str) -> dict:
    """Query selects a section even at the tail; source is never summarized away."""
    from . import memory

    info = _document(artifact)
    sections = info["sections"]
    # The worker receives a window of source text. Score that window directly
    # so both term rarity and matches spanning a storage chunk boundary count.
    start = _preview_offset(artifact["body"], memory._tokens(query), PREVIEW_CHARS)
    end = min(len(artifact["body"]), start + PREVIEW_CHARS)
    # Compact pointer: all sections remain in the on-demand read index, not prompt.
    compact = [{k: s[k] for k in ("start", "end", "title")} for s in sections]
    selected_index = min(start // PART_CHARS, len(sections) - 1)
    index = compact[max(0, selected_index - 1) : selected_index + 2]
    return {
        **artifact,
        "body": artifact["body"][start:end],
        "preconditions": artifact.get("preconditions", "")[:1200],
        "experience": {
            **info,
            "sections": index,
            "format_version": 2,
            "section_count": len(sections),
            "preview_start": start,
            "preview_end": end,
            "conditions_chars": len(artifact.get("preconditions", "")),
            "conditions_sha256": digest(artifact.get("preconditions", "")),
            "conditions_complete": len(artifact.get("preconditions", "")) <= 1200,
            "usage_rule": "If conditions_complete=false, read all of section=conditions before use. This excerpt covers only part of the document.",
            "read_tool": "era_read_experience",
            "complete_body": False,
        },
    }


def report_view(artifact: dict | None) -> dict | None:
    """Receipt/inspect never pushes a megabyte back into the client context."""
    if artifact is None:
        return None
    source = section_reference(artifact["id"])
    if source:
        artifact = {**artifact, "source_section": source}
    row = db.long_experience_records().admission(artifact["id"])
    if not row:
        return artifact
    info = _document(artifact)
    admission = json.loads(row["admission_json"])
    return {
        **artifact,
        "body": "",
        "preconditions": artifact.get("preconditions", "")[:1200],
        "experience": {
            "format_version": 2,
            "preview_start": 0,
            "preview_end": 0,
            "section_index_sha256": info["section_index_sha256"],
            "chars": info["chars"],
            "sha256": info["sha256"],
            "chunk_chars": PART_CHARS,
            "section_count": len(info["sections"]),
            "complete_body": False,
            "read_tool": "era_read_experience",
            "conditions_chars": len(artifact.get("preconditions", "")),
            "conditions_sha256": digest(artifact.get("preconditions", "")),
            "conditions_complete": len(artifact.get("preconditions", "")) <= 1200,
            "review_coverage": {k: admission[k] for k in ("parts", "all_parts_checked", "all_parts_accepted", "consistency_accepted")},
        },
    }


def complete_pointer(artifact: dict) -> dict:
    """Describe the exact bytes delivered for a complete addressed section."""
    view = report_view(artifact)
    if not view or not view.get("experience"):
        raise ValueError("experience_document_registration_missing")
    return {**view["experience"], "complete_body": True, "preview_end": len(artifact["body"]), "conditions_complete": True}


def verified_pointer(item: dict) -> dict:
    """Derive a read pointer from the *verified* old receipt only for complete sections.

    A legacy preview cannot establish the omitted index. In that case callers
    must request a new delivery. The immutable original is never overwritten.
    """
    lease = item["experience"]
    if is_sha256(lease.get("section_index_sha256")):
        return lease
    body = item.get("body", "")
    conditions = item.get("preconditions", "")
    if (
        lease.get("format_version") is not None
        or not lease.get("complete_body")
        or not item.get("source_section")
        or lease.get("chars") != len(body)
        or digest(body) != lease.get("sha256")
        or digest(conditions) != lease.get("conditions_sha256")
    ):
        raise ValueError("experience_receipt_incomplete_request_new_delivery")
    return {
        **lease,
        "format_version": 2,
        "preview_start": 0,
        "preview_end": len(body),
        "conditions_complete": True,
        "section_index_sha256": digest(json.dumps(chunks(body), ensure_ascii=False)),
        "derived_from": digest(json.dumps(item, sort_keys=True, ensure_ascii=False)),
    }


def _check_registered_index(row: Row | dict | None, lease: dict) -> None:
    if (
        not row
        or row["live_sha256"] != lease["sha256"]
        or row["sha256"] != lease["sha256"]
        or row["chars"] != lease["chars"]
        or digest(row["sections_json"]) != lease["section_index_sha256"]
    ):
        raise ValueError("experience_source_changed_or_offset_invalid")


def _registered_page(store: LongExperienceRecords, artifact_id: str, version: int, lease: dict, offset: int, limit: int) -> dict:
    row = store.registered_page(artifact_id, version)
    _check_registered_index(row, lease)
    if not row or offset > row["chars"]:
        raise ValueError("invalid_experience_read_range")
    end = min(offset + limit, row["chars"])
    text = ""
    if end > offset:
        index = json.loads(row["sections_json"])
        first, last = offset // PART_CHARS, (end + PART_CHARS - 1) // PART_CHARS
        start = first * PART_CHARS
        # Postgres `substring` addresses characters directly, so the recorded
        # (already character-based) section boundaries read straight off the
        # database with no byte-offset bookkeeping, unlike the SQLite BLOB build.
        page_end = index[last - 1]["end"] if last - 1 < len(index) else row["chars"]
        page = store.body_range(artifact_id, start, page_end)
        for item in index[first:last]:
            chunk = page[item["start"] - start : item["end"] - start]
            if digest(chunk) != item["sha256"]:
                raise ValueError("experience_section_digest_mismatch")
        text = page[offset - start : end - start]
    return {
        "artifact_id": artifact_id,
        "version": version,
        "offset": offset,
        "next_offset": end,
        "text": text,
        "chars": len(text),
        "sha256": row["sha256"],
        "part_sha256": digest(text),
        "section": "body",
        "eof": end == row["chars"],
        "total_chars": row["chars"],
    }


def read_part(agent_id: str, borrow_id: str, artifact_id: str, version: int, offset: int = 0, limit: int = PART_CHARS, section: str = "body") -> dict:
    """Read a bounded character range after checking the borrower, document version and delivery grant."""
    from . import borrows, memory, envs

    if type(version) is not int or type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= PART_CHARS:
        raise ValueError("invalid_experience_read_range")
    if section not in ("body", "conditions"):
        raise ValueError("invalid_experience_section")
    with db.WRITE_LOCK, db.document_read() as store:
        b = store.borrow(borrow_id)
        if not b or b["agent_id"] != agent_id or b["closed_at"] is not None or b["expires_at"] <= db.now():
            raise PermissionError("experience_borrow_not_open_or_not_owned")
        task = _owner(agent_id, b["task_id"])
        if task["status"] == "закрыта":
            raise PermissionError("experience_task_closed")
        receipt = borrows.current_delivery(borrow_id)
        delivered = next((a for a in receipt["artifacts"] if a["id"] == artifact_id and a["version"] == version), None)
        if not delivered or not delivered.get("experience"):
            raise PermissionError("experience_not_in_borrow")
        lease = verified_pointer(delivered)
        index_pin = lease.get("section_index_sha256")
        if not is_sha256(index_pin):
            raise ValueError("experience_receipt_incomplete_request_new_delivery")
        row = store.permissions(artifact_id)
        art = dict(row) if row else None
        if not art or art["version"] != version or art["retired"] or art["status"] not in memory.READABLE:
            raise PermissionError("experience_version_not_readable")
        now = db.now()
        from . import provenance

        if not provenance.is_usable(artifact_id, now=now)["usable"]:
            raise PermissionError("experience_lineage_unavailable")
        if not provenance.within_window(art, now):
            raise PermissionError("experience_expired")
        ag = store.agent_environment(agent_id)
        if ag is None:
            raise PermissionError("experience_agent_missing")
        harness = envs.harness_active(ag["env"])
        if not memory.check_pre(art.get("pre_json", "[]"), {"env": ag["env"], "tools": (harness or {}).get("tools", [])}):
            raise PermissionError("experience_preconditions_changed")
        source = _section_reference(store, artifact_id)
        if "source_section" in delivered and delivered["source_section"] != source:
            raise ValueError("addressed_document_source_binding_changed")
        # A section may still be read as a record if a neighbouring step
        # expires. That is never a grant to reapply an obsolete plan.
        source_info = {"source_section": source, "applicability_not_revalidated": True, "read_only": True} if source else {}
        if lease.get("derived_from"):
            source_info["pointer_derived_from"] = lease["derived_from"]
        conditions = art.get("preconditions", "")
        conditions_hash = digest(conditions)
        if conditions_hash != lease["conditions_sha256"]:
            raise ValueError("experience_source_changed_or_offset_invalid")
        if section == "body":
            return {**_registered_page(store, artifact_id, version, lease, offset, limit), **source_info}
        row = store.registered_page(artifact_id, version)
        _check_registered_index(row, lease)
        if offset > len(conditions):
            raise ValueError("invalid_experience_read_range")
        text = conditions[offset : offset + limit]
        end = offset + len(text)
        return {
            "artifact_id": artifact_id,
            "version": version,
            "offset": offset,
            "next_offset": end,
            "text": text,
            "chars": len(text),
            "sha256": conditions_hash,
            "part_sha256": digest(text),
            "section": section,
            "eof": end == len(conditions),
            "total_chars": len(conditions),
            **source_info,
        }


def section_reference(artifact_id: str) -> dict | None:
    """Validated source identity/range, with no unrequested raw source in output."""
    with db.WRITE_LOCK, db.document_read() as store:
        return _section_reference(store, artifact_id)


def _addressed_source(store: LongExperienceRecords, source_id: str) -> dict:
    row = store.addressed_source(source_id)
    if not row or digest(row["body"]) != row["sha256"]:
        raise ValueError("addressed_document_source_binding_changed")
    body = row["body"]
    manifest = json.loads(row["admission_json"])
    ranges = []
    for part in manifest["parts"]:
        start, end = part["start"], part["end"]
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(body):
            raise ValueError("addressed_document_source_binding_changed")
        ranges.append(digest(body[start:end]))
    source = {key: row[key] for key in ("sha256", "class_key", "env", "author_id")}
    source.update(id=source_id, chars=len(body), manifest=manifest, ranges=ranges)

    return source


def _section_reference(store: LongExperienceRecords, artifact_id: str) -> dict | None:
    part = store.addressed_section(artifact_id)
    if not part:
        return None
    source = _addressed_source(store, part["source_id"])

    artifact = store.section_artifact(artifact_id)
    index = part["part_index"]
    if (
        not artifact
        or type(index) is not int
        or not 0 <= index < len(source["ranges"])
        or source["ranges"][index] != part["sha256"]
        or digest(artifact["body"]) != part["sha256"]
    ):
        raise ValueError("addressed_document_source_binding_changed")
    manifest = source["manifest"]
    expected = manifest["parts"][index]
    if (
        expected["start"] != part["start_offset"]
        or expected["end"] != part["end_offset"]
        or expected["sha256"] != part["sha256"]
        or expected["metadata"] != json.loads(part["metadata_json"])
        or expected["metadata"]["beacon"] != json.loads(artifact["beacon_json"])
        or expected["metadata"]["pre"] != json.loads(artifact["pre_json"])
        or expected["metadata"].get("preconditions", "") != artifact["preconditions"]
        or artifact["version"] != 1
        or artifact["author_id"] != source["author_id"]
        or artifact["class_key"] != source["class_key"]
        or artifact["env"] != source["env"]
    ):
        raise ValueError("addressed_document_section_manifest_changed")
    deps = json.loads(part["dependencies_json"])
    rows = {r["part_index"]: r["artifact_id"] for r in store.section_ids(source["id"])}
    global_contract = manifest.get("global_contract")
    if not global_contract:
        raise ValueError("addressed_document_dependencies_changed")
    from ..core import section_policy

    section_policy.validate_contract(global_contract, source["sha256"], len(manifest["parts"]))
    required = section_policy.dependencies(manifest["parts"], global_contract, part["part_index"])
    if len(rows) != len(manifest["parts"]) or any(n not in rows for n in required):
        raise ValueError("addressed_document_dependencies_changed")
    exact = [{"artifact_id": rows[n], "version": 1} for n in required]
    if deps != exact:
        raise ValueError("addressed_document_dependencies_changed")
    return {
        "source_id": source["id"],
        "source_sha256": source["sha256"],
        "source_chars": source["chars"],
        "part_index": part["part_index"],
        "start": part["start_offset"],
        "end": part["end_offset"],
        "part_sha256": part["sha256"],
        "dependencies": deps,
        "obligations": expected["metadata"]["obligations"],
        "complete_source_preserved": True,
        "global_contract": global_contract,
        "readiness_policy": "verified-global-and-closed-sections-v2",
    }
