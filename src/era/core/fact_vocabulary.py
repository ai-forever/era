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
Keep the exact role, direction, event and qualifiers. Keep instance, time and polarity
in the evidence. Never put the answer in these labels or generalize an unknown link.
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
