"""Versioned *derived* coordinates. The original task proof and signed cards never change.

The direct equivalences below are deliberately small. Unrecognized commands,
requirements, numbers, units, relations and channel restrictions are not stemmed.
Confirmed alternatives and second-reader arbitration are owned by the platform.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import re
import unicodedata

from ..core.situation_schema import DUAL_SCHEMA
from ..foundation.runtime_io import digest

VERSION = "functional-address-x6.10"
LEGACY = "functional-address-v1"
_MODE: ContextVar[str] = ContextVar("address_search_mode", default="active")
_SHADOW: ContextVar[list[dict] | None] = ContextVar("address_shadow", default=None)


def current_mode() -> str:
    """Return the search mode for this context."""
    return _MODE.get()


@contextmanager
def search_mode(mode: str) -> Iterator[list[dict]]:
    """Owner setting, never accepted as a field of an untrusted task.

    Shadow runs compare addresses only. They neither start a second borrow nor
    touch practice, weights, receipts, budgets or model providers.
    """
    if mode not in ("active", "legacy", "shadow"):
        raise ValueError("invalid_address_search_mode")
    report: list[dict] = []
    m = _MODE.set(mode)
    token = _SHADOW.set(report if mode == "shadow" else None)
    try:
        yield report
    finally:
        _SHADOW.reset(token)
        _MODE.reset(m)


def applies(situation: dict) -> bool:
    """Check whether the situation uses dual-schema evidence."""
    return situation.get("encoding_evidence", {}).get("schema") == DUAL_SCHEMA


def active(situation: dict) -> bool:
    """Check whether the dual-schema search can select results for this task."""
    return applies(situation) and current_mode() == "active"


@contextmanager
def pinned(situation: dict, snapshot: dict | None) -> Iterator[None]:
    """A borrow started before v5 must never gain new routes after restart."""
    if snapshot is None or not applies(situation):
        yield
        return
    version = snapshot.get("search_version", LEGACY)
    if version not in (VERSION, LEGACY):
        raise ValueError("unknown_pinned_search_version")
    token = _MODE.set("active" if version == VERSION else "legacy")
    try:
        yield
    finally:
        _MODE.reset(token)


def functional_label(value: str) -> str:
    """Normalize Unicode, case and whitespace for label comparison."""
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _sentence(value: str) -> str:
    # Do not strip repeated periods, identifiers, numeric suffixes or units.
    value = functional_label(value)
    if re.search(
        r"\b(?:file|filename|pathname|path|identifier|literal|suffix(?! sums?\b)|extension|key|token|value of|named|code|variable|password|label|attribute)\b",
        value,
    ):
        return value
    return value[:-1] if re.search(r"(?:^| )[a-z]{3,}\.$", value) else value


@lru_cache(maxsize=2048)
def coordinates(goal: str, relation: str) -> tuple[str, str]:
    """A single projection used for both sides without editing their labels."""
    goal, relation = _sentence(goal), _sentence(relation)
    if relation in {"input to result", "inputs to result"}:
        relation = "inputs to result"
        verb, sep, obj = goal.partition(" ")
        if obj:
            verb = {"produce": "prepare", "compute": "calculate"}.get(verb, verb)
            goal = verb + sep + obj
    return goal, relation


def derived(address: dict) -> dict:
    """Build normalized search coordinates from a beacon address."""
    goal, relation = coordinates(address["goal"], address["relation"])
    return {
        "schema": VERSION,
        "goal": goal,
        "relation": relation,
        "constraints": sorted(set(address["constraints"])),
    }


def source_sentence_equivalents(situation: dict) -> dict[str, tuple[str, str, str]]:
    """One punctuation variant under a dual reader's exact source witness.

    Only plain named-standard instructions qualify. The period is demonstrably
    outside the source identifier, at the end of its entire sentence. Neither
    arbitrary prose nor an ungrounded string may generate a new equivalence.
    """
    proof = situation.get("encoding_evidence", {})
    if not applies(situation) or proof.get("claim_policy") != "independent-instruction-v1":
        return {}
    review = proof.get("review", {})
    sources = review.get("sources", [])
    if len(sources) != 1 or review.get("alignment"):
        return {}
    row = sources[0]
    kind, name = row.get("kind"), row.get("name")
    if kind not in {"specification", "standard", "protocol", "procedure"} or not isinstance(name, str):
        return {}
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", name):
        return {}
    quote = row.get("source_quote", "")
    match = re.fullmatch(r"(?:[Uu]se|[Aa]pply|[Ff]ollow) " + kind + " (" + re.escape(name) + r")\.", quote)
    start = row.get("start")
    if not match or type(start) is not int or row.get("end") != start + len(quote):
        return {}
    if row.get("match_start") != start + match.start(1) or row.get("match_end") != start + match.end(1):
        return {}
    text = functional_label(quote)
    accepted = {text, text[:-1]}.intersection(situation["constraints"])
    if len(accepted) != 1:
        return {}
    term = accepted.pop()
    evidence = [r for r in proof.get("constraint_evidence", []) if r.get("constraint") == term]
    if len(evidence) != 1:
        return {}
    witness = evidence[0]
    if any(witness.get(k) != row.get(k) for k in ("fragment_id", "source_quote", "start", "end")):
        return {}
    if witness.get("match_start") != start or witness.get("match_end") != start + len(term):
        return {}
    return {text[:-1] if term == text else text: (term, "source." + kind + ".id", name)}


def source_sentence_match(
    equivalents: dict[str, tuple[str, str, str]],
    requested: set[str],
    stored: set[str],
    cards: list[dict],
) -> bool:
    """A single differing term may match only with the same typed, case-sensitive source on every candidate."""
    delta = stored - requested
    if len(delta) != 1 or len(stored) != len(requested):
        return False
    match = equivalents.get(next(iter(delta)))
    if not match:
        return False
    term, field, name = match
    if requested - stored != {term}:
        return False
    for card in cards:
        rules = [c for c in card.get("pre", []) if c.get("fact") == field]
        if len(rules) != 1 or rules[0].get("op") != "eq" or rules[0].get("value") != name:
            return False
    return bool(cards)


def proposal_key(goal: str, relation: str) -> str | None:
    """Optional narrow alternative: English deliverable with a determiner.

    This is only useful for a *question* and never establishes an exact match.
    Deliberately keep action verb, object, word order, number and qualifiers.
    """
    if relation != "inputs to result":
        return None
    verb, _, obj = goal.partition(" ")
    if verb not in {"prepare", "calculate"} or not obj:
        return None
    obj = re.sub(r"^(?:a |an |the )", "", obj)
    if not obj or not obj[0].isalpha():
        return None
    return verb + " " + obj


def related_terms(goal: str, relation: str) -> set[str]:
    """Weak overlap is owner-side diagnostics only; never produce a choice ID."""
    if relation != "inputs to result":
        return set()
    verb, _, obj = goal.partition(" ")
    if verb not in {"prepare", "calculate"}:
        return set()
    return {t for t in obj.split() if len(t) >= 3 and t.isalpha() and t not in {"the", "and", "for", "from", "with"}}


def summary(result: dict) -> dict:
    """Project search results into fields used for shadow comparisons."""
    return {
        "state": result["state"],
        "ids": sorted(result["artifact_ids"]),
        "options": sorted(result.get("compatible_choices", [])),
        "review_required": bool(result.get("scope_review_required")),
    }


def observe(situation: dict, old: dict, new: dict) -> None:
    """Send a comparison of both searches to the current shadow observer."""
    sink = _SHADOW.get()
    if sink is None:
        return
    before, after = summary(old), summary(new)
    sink.append(
        {
            "query": digest({k: situation[k] for k in ("goal", "relation", "constraints")}),
            "before": before,
            "after": after,
            "changed": before != after,
            "version": VERSION,
        }
    )


_INDEX: ContextVar[dict[tuple[str, str], tuple[str, str]] | None] = ContextVar("address_cache", default=None)


@contextmanager
def projection_cache(records: list[tuple[dict, dict]]) -> Iterator[None]:
    """Admit only re-derived keys. Rows, ACLs and eligibility still come from the live store."""
    pairs = {}
    for address, projection in records:
        if derived(address) != projection:
            raise ValueError("address_projection_mismatch")
        pairs[(address["goal"], address["relation"])] = (projection["goal"], projection["relation"])
    token = _INDEX.set(pairs)
    try:
        yield
    finally:
        _INDEX.reset(token)


def published_pair(goal: str, relation: str) -> tuple[str, str]:
    """Resolve the indexed coordinates for a published goal and relation."""
    keys = _INDEX.get()
    if keys is not None and (goal, relation) in keys:
        return keys[(goal, relation)]
    return coordinates(goal, relation)
