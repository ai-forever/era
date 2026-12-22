"""Literal, versioned bindings for statements. No attempt to infer truth from authorship."""

from __future__ import annotations

import hashlib
import re
import unicodedata

from .worker_report import POSITIVE_FIELDS, fact_field
from .fact_passage import qualification

SCHEMA = "era-fact-v1"
_DRAFT = {"subject", "value", "period", "polarity"}
_HEX = re.compile("[0-9a-f]{64}")
_EVIDENCE = re.compile(r"Evidence (?:journal\[(\d+):(\d+)\]|tool) SHA256: ([0-9a-f]{64})")
FACT_PROMPT = """
For Type: fact only, add claim with subject, value, period and polarity. Use null if the result
is not one self-contained declarative assertion or its participants cannot be bound literally.
Subject, requested value and period must be exact, disjoint quotes from the result, not guesses.
Use "" for period only for an unqualified statement. Preserve negation. Prefer a unique, specific
subject phrase including all distinguishing names. Encode the relation in the direction subject
to value. Index the assertion, never the act of checking a passage or the reporter's generic goal.
For example 'Orion's winter session moved to Lima' binds Orion's winter session to Lima. Never
use a document identifier, a quotation of the claim, or the answer as a reader prerequisite.
Separate attribution from actual conditions of use. An author's "when" describing the reported
event, same participants or cited account is provenance. The reader need not know the source,
participant roles or the answer. The owner checks subject, relation, period and the original
passage independently. Keep those in claim, address and the citation. Never add a tautology
like "question concerns the same event" or the subject's own name to beacon.pre. For a simple
reported observation with no other requirement set beacon.pre to []. Source attribution alone
is not an instruction to consult a particular source. Preserve ALL actual conditions, including any
explicit source restriction, environment, tool, dates, scope and permission. If a necessary
restriction cannot be encoded use null. Do not copy private source names into the statement.
"""


def norm(value: str) -> str:
    """Normalize a human label without altering storage or proof bytes."""
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def contains(phrase: str, text: str) -> bool:
    """Check an entire label or phrase on word boundaries."""
    return bool(phrase and re.search(r"(?<!\w)" + re.escape(norm(phrase)) + r"(?!\w)", norm(text)))


def parts(body: str) -> tuple[str, str, tuple[int, int] | None]:
    """Extract a single result and its citation from a structured fact."""
    fields = [k for k in POSITIVE_FIELDS if k != "evidence"]
    lines = body.splitlines()
    if len(lines) != len(fields) + 2 or lines[0] != "Type: fact":
        raise ValueError("unbound_fact")
    data = {}
    for k, line in zip(fields, lines[1:-1], strict=True):
        data[k] = fact_field(line, k)
    match = _EVIDENCE.fullmatch(lines[-1])
    if not match:
        raise ValueError("invalid_fact_citation")
    span = (int(match[1]), int(match[2])) if match[1] else None
    return data["result"], match[3], span


def binds_journal(body: str, journal: str) -> bool:
    """Check the cited span against this publication. A citation proves neither truth nor independent origin."""
    try:
        _, source, span = parts(body)
    except ValueError:
        return False
    if not span or not isinstance(journal, str):
        return False
    i, j = span
    return 0 <= i < j <= len(journal) and 4 <= j - i <= 512 and hashlib.sha256(journal[i:j].encode()).hexdigest() == source


def explicit_denial(text: str) -> bool:
    """Do not resolve explicit negation by an affirmative model label."""
    return bool(re.search(r"\b(?:not|never|no|false|denied|cancelled|retracted|withdrawn|не|нет|никогда|отмен\w*|опроверг\w*)\b|n['’]t\b", text, re.I))


def citation_quality(journal: str, span: tuple[int, int], statement: str) -> str:
    """Reject clipped clauses. Only a complete, unqualified quotation may skip source review."""
    i, j = span
    quote = journal[i:j]
    line_start = journal.rfind("\n", 0, i) + 1
    before = journal[line_start:i].strip()
    after = journal[j:].partition("\n")[0].strip()
    header = re.fullmatch(r"\[[\w.-]+ [\w.-]+\]", before)
    if (before and not header and not before.endswith((".", "!", "?"))) or (after and not quote.endswith((".", "!", "?"))):
        return "clipped"
    if (
        qualification(journal, span)
        or after
        or before
        and not header
        or norm(quote) != norm(statement)
        or re.search(
            r"\b(?:not|never|no|false|denied|cancelled|retracted|withdrawn|unless|if|не|нет|никогда|отмен\w*|опроверг\w*|если)\b|n['’]t\b", quote, re.I
        )
    ):
        return "review"
    return "literal"


def schema(base: dict) -> dict:
    """Extend an independent copy of the strict typing schema for facts only."""
    from copy import deepcopy

    fmt = deepcopy(base)
    fmt["json_schema"]["name"] = "era_fact_typing_v1"
    form = fmt["json_schema"]["schema"]
    props = {k: {"type": "string", "maxLength": 240, "minLength": int(k != "period")} for k in ("subject", "value", "period")}
    props["polarity"] = {"type": "string", "enum": ["positive", "negative"]}
    form["properties"]["claim"] = {"anyOf": [{"type": "null"}, {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}]}
    form["required"].append("claim")
    return fmt


def validate(claim: dict, address: dict) -> dict:
    """Validate identity, literal fields and disjoint offsets without asserting truth."""
    if not isinstance(claim, dict) or set(claim) != _DRAFT | {"schema", "statement", "source_sha256", "body_sha256", "goal", "relation"}:
        raise ValueError("invalid_fact_binding")
    if not all(isinstance(v, str) for v in claim.values()) or claim["schema"] != SCHEMA or claim["polarity"] not in ("positive", "negative"):
        raise ValueError("invalid_fact_identity")
    if not all(_HEX.fullmatch(claim[k]) for k in ("body_sha256", "source_sha256")):
        raise ValueError("invalid_fact_digest")
    if any(claim[k] != address[k] for k in ("goal", "relation")):
        raise ValueError("invalid_fact_address")
    statement = claim["statement"]
    if not 1 <= len(statement) <= 4096 or len(statement.splitlines()) != 1:
        raise ValueError("invalid_fact_text")
    spans: list[tuple[int, int]] = []
    for field in ("subject", "value", "period"):
        phrase = claim[field]
        if not phrase and field == "period":
            continue
        if not phrase.strip() or phrase.strip() != phrase or len(phrase) > 240 or not re.search(r"\w", phrase):
            raise ValueError("invalid_fact_field")
        positions = list(re.finditer(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", statement))
        if len(positions) != 1:
            raise ValueError("unbound_fact_field")
        start, end = positions[0].span()
        if any(start < b and end > a for a, b in spans):
            raise ValueError("overlapping_fact_fields")
        spans.append((start, end))
    return dict(claim)


def issue(body: str, draft: dict, meta: dict) -> dict:
    """Pin literal spans and evidence on the owner side. Never erase a missing prerequisite."""
    if not isinstance(draft, dict) or set(draft) != _DRAFT:
        raise ValueError("invalid_fact_draft")
    statement, source, _ = parts(body)
    addr = meta["address"]
    claim = validate(
        dict(
            draft,
            schema=SCHEMA,
            statement=statement,
            goal=addr["goal"],
            relation=addr["relation"],
            source_sha256=source,
            body_sha256=hashlib.sha256(body.encode()).hexdigest(),
        ),
        addr,
    )
    for c in meta["pre"]:
        terms = set(re.findall(r"\w+", c["fact"].replace("_", " ")))
        values = c.get("value")
        if "id" in terms and "source" in terms or any(contains(claim["value"], str(v)) for v in (values if isinstance(values, list) else [values])):
            raise ValueError("fact_prerequisite_needs_review")
    if any(contains(claim["value"], s) for s in [addr["goal"], addr["relation"], *addr["constraints"]]):
        raise ValueError("answer_in_fact_address")
    return claim


def bound(card: dict, meta: dict) -> dict:
    """Rebuild the claimed binding over the actual stored version and kind."""
    c = validate(meta["claim"], meta["address"])
    if issue(card["body"], {k: c[k] for k in _DRAFT}, meta) != c or card["kind"] != "знание":
        raise ValueError("stale_fact_binding")
    return c
