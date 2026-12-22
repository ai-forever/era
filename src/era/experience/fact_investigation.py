"""Limit a model's finding to what the current citation and authorized owner observations support."""

from __future__ import annotations

import math
import re
import time

from ..core import fact_binding
from ..foundation.runtime_io import digest, is_sha256
from .intake_verdicts import require

_FACETS = {
    "h1": ("direct", "traceable", "bare", "missing"),
    "h2": ("contradiction", "material_gap", "no_conflict"),
    "h3": ("matched", "ambiguous", "mismatch"),
    "dependence": ("single", "shared", "unknown", "distinct"),
}


def schema() -> dict:
    """Categorical observations and a literal supporting span, without a model-generated confidence score."""
    props: dict[str, dict] = {k: {"type": "string", "enum": list(v)} for k, v in _FACETS.items()}
    props["anchor"] = {"type": "string", "maxLength": 512}
    return dict(type="object", properties=props, required=list(props), additionalProperties=False)


def _active(record: dict, now: float) -> bool:
    values: tuple = (record.get("observed_at"), record.get("valid_until"))
    return (
        is_sha256(record.get("root_sha256"))
        and all(type(t) in (float, int) and -1e20 < t < 1e20 and math.isfinite(t) for t in values)
        and record["observed_at"] <= now < record["valid_until"]
        and record["observed_at"] > 0
    )


def _origin_groups(item: dict, evidence: dict) -> dict[str, set[str]]:
    """Keep ambiguous attribution separate from the count of distinct observations."""
    now = time.time()
    groups: dict[str, set[str]] = {}
    for primary in evidence.get("origins", []):
        if not isinstance(primary, dict):
            continue
        for r in (primary, *primary.get("copies", [])):
            if not isinstance(r, dict) or not _active(r, now):
                continue
            observation = r.get("observation_group_sha256") or r.get("observation_sha256") or r["root_sha256"]
            pin = digest(["bound-observation", item.get("result"), item.get("evidence"), observation])
            groups.setdefault(pin, set()).add(r["root_sha256"])
    return groups


def origin_keys(item: dict, evidence: dict) -> list[str]:
    """Pin each active observation, not the arbitrary representative of a set of copies."""
    return sorted(_origin_groups(item, evidence))


def revision(evidence: dict) -> str:
    """Changing an observation's lifetime reopens the review but adds no proof."""
    return digest(sorted(digest(r) for r in evidence.get("origins", []) if isinstance(r, dict) and _active(r, time.time())))


def project(item: dict, evidence: dict) -> dict:
    """Only nonidentifying, authorized context may accompany the original observation."""
    groups = _origin_groups(item, evidence)
    keys = sorted(groups)
    data = {"verified_origins": len(keys), "origin_bindings": keys, "origin_revision": revision(evidence)}
    if groups and not any(len(roots) == 1 for roots in groups.values()):
        data["ambiguous_origin"] = True
    # Pending reports cannot influence a decision. Indirect context is never an extra vote.
    data["related"] = [
        {"statement": r["statement"], "status": r["status"]}
        for r in evidence.get("related", [])
        if isinstance(r, dict) and r.get("status") in ("confirmed", "attributed", "probable", "supported") and isinstance(r.get("statement"), str)
    ]
    author = evidence.get("author") or {}
    data["author"] = {
        k: author[k]
        for k in ("topic", "effective", "legacy", "coefficient", "score", "reputation", "w_author")
        if k in author and (isinstance(author[k], str) if k == "topic" else type(author[k]) in (int, float) and -1e20 < author[k] < 1e20)
    }
    return data


def _wording(value: str) -> str:
    return " ".join(re.findall(r"\w+", fact_binding.norm(value)))


def _anchor_position(anchor: str, journal: str) -> int:
    # Bind to a real passage. A metadata line cannot be cited as an observation.
    offset = 0
    for line in journal.splitlines(keepends=True):
        if not line.lstrip().startswith("{") and anchor in line.splitlines()[0]:
            return offset + line.index(anchor)
        offset += len(line)
    return -1


def _detail(anchor: str, claim: str) -> set[str]:
    """Require material beyond the claim, linked to it by a distinguishing term."""
    text, statement = _wording(anchor), _wording(claim)
    if not text or not statement or text in statement:
        return set()
    # If FA cited a whole report, a preamble followed by a verbatim copy is
    # not an independent observation. Ask for the actual detail in the record.
    words = set(text.replace(statement, " ").split())
    original = set(statement.split())
    shared = words & original
    # A grammatical connector or an isolated number is not an entity/value link.
    common = {"the", "and", "for", "from", "with", "was", "has", "had", "that", "were", "this", "это", "для", "был", "была"}
    linked = any(w not in common and len(w) >= 3 and not w.isdecimal() for w in shared)
    # Also support short labels, e.g. a two-letter measurement unit with a value.
    linked = linked or any(w.isdecimal() for w in shared) and any(len(w) >= 2 and w.isalpha() and w not in common for w in shared)
    if not linked:
        return set()
    return {w for w in words - original - common if len(w) >= 2 or w.isdecimal()}


def numeric_conflict(claim: str, citation: str) -> bool:
    """Flag changed numbers in otherwise identical statements, retaining signs and decimal points."""
    pattern = r"[-+−]?\d+(?:[.,]\d+)*"
    left, right = fact_binding.norm(claim), fact_binding.norm(citation)
    return re.sub(pattern, "#", left) == re.sub(pattern, "#", right) and re.findall(pattern, left) != re.findall(pattern, right)


def adds_support(current: dict, previous: dict) -> bool:
    """A changed assessment, a reselected substring or an edited check does not add an observation."""
    if not current.get("grounded"):
        return False
    prior = previous.get("findings", {})
    if current["anchor_sha256"] == prior.get("anchor_sha256"):
        return False
    return bool(set(current["detail_pins"]).difference(prior.get("detail_pins", [])))


def finding(row: dict, ctx: dict, item: dict, journal: str, *, siblings: tuple[str, ...] = ()) -> dict:
    """Validate all three hypotheses together. A positive opinion is never proof of independence."""
    facets = row.get("findings")
    if facets is None and "findings" not in row:
        # Legacy closed responses can support attribution only, unless the owner supplies evidence.
        return {}
    require(isinstance(facets, dict) and set(facets) == {*_FACETS, "anchor"}, "Provide h1, h2, h3, dependence and anchor in findings.")
    require(all(row["findings"][k] in values for k, values in _FACETS.items()), "Use the allowed findings categories.")
    data = row["findings"]
    anchor = data["anchor"]
    start = _anchor_position(anchor, journal) if isinstance(anchor, str) and 0 < len(anchor) <= 512 else -1
    require(
        isinstance(anchor, str) and (not anchor or bool(_wording(anchor)) and start >= 0),
        "Copy an exact grounding passage from the journal, not metadata. Use an empty anchor if there is none.",
    )
    positive = data["h1"] in ("traceable", "direct")
    claim = str(item.get("result", ""))
    detail = _detail(anchor, claim)
    sibling = bool(anchor and any(anchor in quote and quote != item.get("evidence") for quote in siblings))
    grounded = bool(detail and not sibling and not numeric_conflict(claim, anchor))
    # An owner-checked observation can ground a concise quote even when the quote repeats the result verbatim.
    external = bool(ctx["verified_origins"])
    missing = (not external and not (positive and grounded)) or data["h1"] == "missing" or data["h2"] == "material_gap" or data["h3"] != "matched"
    return dict(
        **{k: data[k] for k in _FACETS},
        anchor_sha256=digest(anchor),
        anchor_span=[start, start + len(anchor)] if anchor else [],
        detail_pins=sorted(digest(word) for word in detail),
        grounded=grounded,
        needs_evidence=missing or data["h2"] == "contradiction",
    )


def confidence(findings: dict, row: dict, ctx: dict, held: bool, mismatch: bool, negative: bool) -> str:
    """Classify intake status separately from publication or subsequent trust resolution."""
    if negative:
        return "rejected"
    if held:
        if (
            mismatch
            or row["relation"] == "conflicts"
            or row["assessment"] == "contradicted"
            or findings.get("h2") == "contradiction"
            or findings.get("h3") == "mismatch"
        ):
            return "disputed"
        return "pending"
    return "supported" if ctx["verified_origins"] and not ctx.get("ambiguous_origin") else "probable"
