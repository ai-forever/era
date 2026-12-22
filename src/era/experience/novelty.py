"""Choose a route for worker proposals from the live corpus, independently of retrieval.

A class, an environment and a populated borrow are not evidence of a shared
procedure. The full scan precedes the judges' smaller comparison window.
Publication repeats the scan while holding the database writer lock.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping

from ..foundation import config, worker_frame
from ..storage import database as db
from . import beacon, fact_panel, fact_trust

Peers = Mapping[str, tuple[str, str]]
_CITATION = re.compile(r"\nEvidence journal\[\d{1,8}:\d{1,8}\] SHA256: [0-9a-f]{64}\Z")
_FIELDS = re.compile(r"^(?:Type|goal|when|action|result|check|limits):\s*", re.M)
_TERMS = re.compile(r"[^\W_]+(?:[./_][^\W_]+)*", re.UNICODE)
_IGNORE = frozenset(
    (
        "the and that for then with from when each this all before after only using use step steps check verify task "
        "read ensure done procedure pattern example optimization tool fact decision result action output input "
        "для при как или если что после перед только шаг шаги проверить проверка результат действие данные"
    ).split()
)


class CorpusChanged(Exception):
    """Retry preparation outside the write transaction after a concurrent admission."""


def current(item: dict) -> bool:
    """Include live, unexpired versions and projected members eligible right now."""
    now = db.now()
    return (
        not item["retired"]
        and item["status"] not in {config.ST_QUARANTINE, "отозван"}
        and (item.get("valid_from") is None or item["valid_from"] <= now)
        and (item.get("valid_until") is None or now < item["valid_until"])
    )


def _body(raw: str) -> str:
    value = raw.replace("\r\n", "\n").strip("\n")
    # Offsets identify a quotation in one worker's own journal. They do
    # not make an otherwise identical procedure a different contribution.
    return _CITATION.sub("", value) if value.startswith("Type: ") and "\naction: " in value else value


def _terms(text: str) -> set[str]:
    return {t for t in _TERMS.findall(_FIELDS.sub("", text).casefold()) if (len(t) > 2 or t.isdigit()) and t not in _IGNORE}


def _metadata(item: dict) -> dict:
    if item.get("beacon"):
        return item["beacon"]
    raw = item.get("beacon_json")
    return json.loads(raw) if raw else {}


def link(candidate: dict, other: dict) -> str:
    """Return a positive connection, never rely on a worker-supplied novelty flag."""
    aid = other["id"]
    meta = _metadata(candidate)
    old = _metadata(other)
    if candidate.get("supersedes") == aid:
        return "predecessor"
    if any(d["artifact_id"] == aid for d in meta.get("dependencies", [])):
        return "dependency"
    raw, previous = _body(candidate["body"]), _body(other["body"])
    if "claim" in meta and "claim" in old:
        # A second quotation is a potential new basis even if the worker
        # copied the same body. Preserve it for review, never count it as
        # independent merely because the quoted bytes differ.
        lhs_claim, rhs_claim = fact_trust.bound(candidate), fact_trust.bound(other)
        if lhs_claim and rhs_claim:
            relation = fact_trust.compare(lhs_claim, rhs_claim)
            if relation == "fact_repeat" and raw == previous:
                return "same_content"
            if relation:
                return relation
            if aid.startswith("art_") and aid in raw:
                return "reference"
            # Generic labels and the worker report template carry little
            # information when distinct literal subjects are already known.
            if raw == previous:
                return "fact_binding_review"
            # A distinct attribute of the same scoped entity can extend a beacon.
            if (
                candidate.get("class_key") == other.get("class_key")
                and candidate.get("env") == other.get("env")
                and fact_trust.scope(lhs_claim)[0] == fact_trust.scope(rhs_claim)[0]
            ):
                return "fact_complement"
            return ""
    if raw == previous:
        return "same_content"
    if aid.startswith("art_") and aid in raw:
        return "reference"
    if meta and old:
        left, right = meta["address"], old["address"]
        if left["goal"] == right["goal"]:
            return "address" if left["relation"] == right["relation"] else "goal"
        # A conflicting value of the same named field still warrants review.
        inputs = {x["fact"] for x in meta["pre"]}
        outputs = {x["fact"] for x in meta["post"]}
        old_outputs = {x["fact"] for x in old["post"]}
        if inputs & old_outputs or outputs & {x["fact"] for x in old["pre"]}:
            return "linked_step"
        if any(len(_terms(fact)) > 1 or any(ch in fact for ch in "._/") for fact in outputs & old_outputs):
            return "shared_output"
        if set(meta.get("coverage", [])) & set(old.get("coverage", [])):
            return "shared_coverage"
    elif candidate["class_key"] == other["class_key"] and not meta and not old:
        # Legacy lessons have no finer address than a functional class.
        return "legacy_class"
    if raw.startswith("Type: ") and previous.startswith("Type: "):
        for field in ("goal", "action"):
            pattern = rf"(?m)^{field}: (.+)$"
            lhs, rhs = re.search(pattern, raw), re.search(pattern, previous)
            if lhs and rhs and lhs[1].strip().casefold() == rhs[1].strip().casefold():
                return "worker_" + field
    terms, prior = _terms(raw), _terms(previous)
    overlap = terms & prior
    if len(overlap) >= 2 and len(overlap) * 2 >= min(len(terms), len(prior)):
        return "content_overlap"
    # Directly delivered versions are useful supporting evidence only if
    # subject matter overlaps. A different card in the same borrow is not.
    if overlap and any((aid, other["version"]) == tuple(ref) for ref in worker_frame.current().get("delivered", [])):
        if len(overlap) >= 2 or any(t in _terms(other.get("title", "")) and len(t) >= 5 for t in overlap):
            return "delivered_subject"
    return ""


def _duplicate(candidate: dict, other: dict) -> bool:
    if candidate.get("supersedes") or candidate.get("version", 1) != 1 or candidate["env"] != other["env"]:
        return False
    a, b = _metadata(candidate), _metadata(other)
    if not (a and b):
        return not a and not b and candidate["class_key"] == other["class_key"]
    return beacon._address_key(a["address"]) == beacon._address_key(b["address"])


def classify(candidate: dict, peers: Peers) -> dict:
    """Check all eligible versions and same-report projections, including an empty borrow."""
    if candidate.get("supersedes") or candidate.get("version", 1) != 1:
        return {"novelty": "related", "reason": "version"}
    matched = None
    for row in db.memory_rows().other_active_artifacts(candidate.get("id", "")):
        other = dict(row)
        if not current(other):
            continue
        if other["id"] in peers:
            epoch, projected = peers[other["id"]]
            if other["status"] == config.ST_NEW:
                if epoch != other["panel_epoch"]:
                    raise ValueError("stale_publication_member")
                other["status"] = projected
            elif other["status"] != projected:
                raise ValueError("report_peer_status_mismatch")
        if other["status"] not in config.READABLE_ARTIFACT_STATUSES:
            continue
        linked = link(candidate, other)
        if not linked:
            continue
        ref = {"artifact_id": other["id"], "version": other["version"]}
        if linked == "same_content" and _duplicate(candidate, other):
            return {"novelty": "duplicate", "reason": "existing_experience", **ref}
        if matched is None:
            matched = {"novelty": "related", "reason": linked, "reference": ref}
    if _metadata(candidate).get("dependencies"):
        return {"novelty": "related", "reason": "dependency"}
    return matched or {"novelty": "new", "reason": "no_related_version"}


def skip_duplicate(proposal: str, route: dict, votes: list[dict]) -> dict:
    """Keep the incoming proposal's private vote history separate from its existing target."""
    result = {
        "reason": "existing_experience",
        "artifact_id": route["artifact_id"],
        "novelty": "related",
        "panel_called": True,
        "votes_accept": sum(v["verdict"] == "принять" for v in votes),
    }
    db.log("опыт.дубликат", proposal, {**result, "version": route["version"]})
    return result


def admit_new(card: dict) -> dict:
    """Persist a separate direct admission event. No panel, vote or application is invented."""
    if card["status"] != config.ST_NEW or card["version"] != 1 or card.get("supersedes") or not current(card):
        raise ValueError("direct_admission_ineligible")
    aid = card["id"]
    proof = {
        "version": card["version"],
        "source_task_id": card["source_task_id"],
        "body_sha256": hashlib.sha256(card["body"].encode()).hexdigest(),
        "status": config.ST_VERIFIED,
        "novelty": "new",
        "panel_called": False,
        "reason": "no_related_version",
    }
    db.judge_records().set_status(config.ST_VERIFIED, aid)
    db.log("опыт.новый", aid, proof)
    fact_panel.record(card, config.ST_VERIFIED)
    return {"artifact_id": aid, "status": config.ST_VERIFIED, "novelty": "new", "panel_called": False, "reason": proof["reason"]}
