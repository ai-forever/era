"""Versioned coordinates for a single, directed information lookup.

The key is for candidate comparison only. Subject identity, applicability,
polarity, provenance and time must still be checked in the source evidence.
"""

from __future__ import annotations

import re
from unicodedata import normalize

POLICY = "directed-fact-v1"
FACT_VOCABULARY_PROMPT = f"""
For one stated or requested fact use {POLICY} in the existing labels only.
Use goal "identify <attribute>" and relation "<subject type> to <attribute>".
Use lower-case English words. Preserve possessive markers in a subject phrase.
Encode the same directed fact consistently on storage and retrieval. Keep distinct roles,
events and units distinct, including absolute quantities, ratios and percentage points.
If the question does not specify a unit, leave the unit open. Never infer a conversion.
Each side of the relation must be a noun phrase of one to ten alphabetic words.
Repeat the attribute verbatim in goal and relation. Use exactly one separator " to ".
Put the concrete entity type on the left. Keep the role, direction, event and unit
of the measured attribute on the right, using compact noun compounds.
For example: goal "identify delivered cargo weight kg", relation
"shipment to delivered cargo weight kg". Keep instance, time, polarity, logical
conditions, comparisons and source requirements in the evidence or applicable
structured fields. Do not lose qualifiers. Never put the answer in the labels or
generalize an unknown link. Exclude articles with numerals and connecting words
such as "of", "for", "in", "at", "by", "or", "both", "latest" from the labels.
Check both noun phrases token by token before returning them. Reserved words are
forbidden even as nouns or modifiers. Prefer a precise noun synonym when one
exists. Report qualifiers remain in the statement and original question, including
version selection, membership, ordinal position, location and period. Never turn
these qualifications into a different relationship or discard them from the fact.
"""
_PHRASE = re.compile(r"[a-z]+(?: [a-z]+){0,9}")
# A possessive is part of the subject, never a free punctuation filter.
_SUBJECT = re.compile(r"(?:[a-z]+(?:'s|(?<=s)')? ){0,9}[a-z]+")
_READ = frozenset({"identify", "determine", "find", "name"})
# Exact whole phrases only. A lexical overlap or a shared suffix is insufficient.
_ALIASES = {
    "date of birth": "birth date",
    "year of birth": "birth year",
    "date of publication": "publication date",
    "year of publication": "publication year",
    "date of creation": "creation date",
    "date of arrival": "arrival date",
    "date of departure": "departure date",
    "time of arrival": "arrival time",
    "time of departure": "departure time",
}
_UNSAFE = frozenset(
    "not no never except exclude excluding unless neither nor without only any none all some either both other "
    "earlier later more less most least new old current previous original prior next former last latest first "
    "before after until since above below required optional forbidden may must shall should can cannot deny allow "
    "and or if else additional alternative different same active inactive open closed true false valid invalid "
    "from by into against for on behalf of with between through as under over via using per according in at "
    "create delete send change update remove transfer make write modify replace cancel grant issue revoke approve reject "
    "one two three four five six seven eight nine ten zero single multiple "
    "access permission authorization source evidence verify calculate unknown unresolved unspecified".split()
)


# The two encoders share the parser's reserved words. Do not repair or relax a
# rejected relation when it is committed or used for retrieval.
FACT_VOCABULARY_PROMPT += "Reserved label words (except the single separator): " + ", ".join(sorted(_UNSAFE | {"to"})) + ".\n"


def _label(value: str) -> str:
    return normalize("NFC", " ".join(value.casefold().split()))


def _directed(goal: str, relation: str) -> tuple[str, str] | None:
    verb, _, raw = goal.replace("’", "'").partition(" ")
    subject, _, target = relation.replace("’", "'").partition(" to ")
    if verb not in _READ or not subject or not target or "to" in (subject + " " + target).split():
        return None
    attribute = _ALIASES.get(target, target)
    stems = [w.removesuffix("'s").removesuffix("'") for w in subject.split()]
    if not _SUBJECT.fullmatch(subject) or not _PHRASE.fullmatch(attribute) or (_UNSAFE | {"to"}).intersection(stems + attribute.split()):
        return None
    short = raw.removeprefix(subject + " ")
    if _ALIASES.get(raw, raw) != attribute and _ALIASES.get(short, short) != attribute:
        return None
    return "identify " + attribute, subject + " to " + attribute


def canonical_pair(goal: str, relation: str) -> tuple[str, str]:
    """Normalize a coherent fact pair together. Preserve both unknown labels."""
    pair = _label(goal), _label(relation)
    return _directed(*pair) or pair


def directed_fact(goal: str, relation: str) -> bool:
    """Check that the information goal names exactly the directed target."""
    return _directed(_label(goal), _label(relation)) is not None


def address_error(goal: str, relation: str) -> dict | None:
    """Diagnose the existing grammar without rewriting either input label."""
    if directed_fact(goal, relation):
        return None
    verb, _, attr = _label(goal).partition(" ")
    subject, _, target = _label(relation).replace("’", "'").partition(" to ")
    stems = [w.removesuffix("'s").removesuffix("'") for w in subject.split()]
    named = stems + _ALIASES.get(target, target).split() + _ALIASES.get(attr, attr).split()
    reserved = sorted((_UNSAFE | {"to"}).intersection(named))
    if not subject or not target or "to" in stems + target.split():
        reason = "relation_separator"
    elif reserved:
        reason = "reserved_label"
    elif verb not in _READ:
        reason = "information_goal"
    elif not _SUBJECT.fullmatch(subject) or not _PHRASE.fullmatch(_ALIASES.get(target, target)):
        reason = "noun_phrase"
    else:
        reason = "goal_target_mismatch"
    return {"reason": reason, "forbidden_words": reserved}


_LOGIC = frozenset(
    "not no never except exclude excluding unless neither nor without only any none all some either both "
    "and or if else before after until since above below required optional forbidden may must shall should "
    "can cannot deny allow true false permission access authorization verify unknown unresolved unspecified".split()
)


def repairable_pair(goal: str, relation: str) -> bool:
    """Only let FA recode an internally consistent pair, never resolve a scope dispute."""
    verb, _, attr = _label(goal).partition(" ")
    subject, _, target = _label(relation).partition(" to ")
    words = (subject + " " + target).split()
    return bool(
        subject
        and target
        and verb in _READ
        and attr in {target, subject + " " + target}
        and "to" not in words
        and not _LOGIC.intersection(words)
        and _UNSAFE.intersection(words)
        and _SUBJECT.fullmatch(subject)
        and _PHRASE.fullmatch(target)
    )
