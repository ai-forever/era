"""Local scope checks for a directed read. No matching rule here grants access or establishes trust."""

from __future__ import annotations

import re

from .fact_binding import contains, norm
from .fact_vocabulary import canonical_pair

# The question frame, not capitalization, delimits an entity. Unresolved adjacent
# terms must not silently disappear, even if a model omitted them during encoding.
_FRAME = frozenset(
    "the a an how where when what which who whom whose much many did does do am is was are were had has have "
    "to of in on for by with about from as at during and it its this that there here "
    "actually indeed really independently действительно фактически реально "
    "как какой каком какого где когда кто что чем кому у для в на из по о об с во за был была было были есть это "
    "находится расположен расположена расположено расположены проходит прошла прошло прошёл прошел состоялась состоялся состоялось".split()
)
_PREDICATES = frozenset(
    "held located based founded born built established took take originate started happened occur occurred measure measured cost weigh "
    "led leads owns founded published released print written served "
    "летает родилась родился открыт открыта открылась состоялись прошли".split()
)
_WORD = re.compile(r"[\w]+(?:['’][\w]+)?")
_GLUE = re.compile(r"[-‐‑–—/&]")
_DIMENSIONS = {
    "place": frozenset("location place venue country state city address headquarters destination birthplace origin region area site town village".split()),
    "time": frozenset("year date time month day period timestamp".split()),
    "person": frozenset("person name leader head director manager collaborator partner recipient sender owner designer author founder".split()),
    "amount": frozenset("quantity size amount magnitude value extent ratio fraction proportion percentage percent length weight cost price".split()),
}
_UNITS = {
    "length": (
        r"(?:kilomet(?:er|re)s?|километр\w*|км|km)",
        r"(?:met(?:er|re)s?|метр\w*|м)",
        r"(?:feet|foot|ft|фут\w*)",
        r"(?:inches|inch|дюйм\w*)",
        r"(?:miles?|миль|мили)",
        r"(?:centimet(?:er|re)s?|сантиметр\w*|см|cm)",
    ),
    "mass": (r"(?:kilograms?|килограмм\w*|kg|кг)", r"(?:grams?|грамм\w*)", r"(?:pounds?|lbs?|фунт\w*)"),
    "money": (r"(?:usd|dollars?|доллар\w*)", r"(?:руб(?:л\w*)?|rub)", r"(?:eur|euros?|евро)", r"(?:gbp|pounds?|фунт\w*)"),
    "ratio": (r"(?:percent(?:age)?|процент\w*)",),
}
_UNIT_PATTERNS = [(group, re.compile(r"(?<![^\W\d_])" + expr + r"(?!\w)", re.I)) for group, variants in _UNITS.items() for expr in variants]


def unit_mismatch(text: str, claim: dict) -> bool:
    """Reject explicit incompatible dimensions even if lost in both encodings."""
    value = claim.get("value", "")
    if not value:
        return False

    def unit_words(s: str) -> str:
        return re.sub(r"[$€₽£%]", lambda m: " " + {"$": "usd", "€": "eur", "₽": "rub", "£": "gbp", "%": "percent"}[m[0]] + " ", s)

    question = unit_words(text)
    requested = {p for _, p in _UNIT_PATTERNS if p.search(question)}
    if not requested:
        return False
    observed = unit_words(value)
    actual = {p for _, p in _UNIT_PATTERNS if p.search(observed)}
    if not actual:
        # A value may be just a number with its unit kept in the cited sentence.
        observed = unit_words(claim.get("statement", ""))
        actual = {p for _, p in _UNIT_PATTERNS if p.search(observed)}
    return bool(actual and not requested.intersection(actual))


def _stem(word: str) -> str:
    return re.sub(r"(?:ing|ed|s)$", "", word).rstrip("e") if len(word) > 4 else word


def extra_name(text: str, subject: str, period: str, claim: dict, *, reviewed: bool) -> bool:
    """Check both sides of the actual mention. A longer name is never a short-name alias."""
    question = norm(text).replace("’", "'")
    if period:
        question = re.sub(r"(?<!\w)" + re.escape(period) + r"(?!\w)", " ", question)
    match = re.search(r"(?<!\w)" + re.escape(subject) + r"(?!\w)", question)
    if not match:
        # The subject may have been supplied separately by a clarification.
        return any(s[0].isupper() for s in _WORD.findall(text)[1:])
    before, after = question[: match.start()], question[match.end() :]
    if _GLUE.search(before[-1:]) or _GLUE.search(after[:1]):
        return True
    left, right = _WORD.findall(before), _WORD.findall(after)
    if contains(subject, after):
        return True
    descriptors = set(claim["relation"].partition(" to ")[2].split())
    statement = norm(claim.get("statement", "")).replace("’", "'")
    predicate = statement.partition(subject)[2].replace(norm(claim.get("value", "")), " ")
    verbs = {_stem(w) for w in _WORD.findall(predicate)[:2]}
    # The word before the entity may be a finite verb, interrogative or introducer.
    if left:
        prev = left[-1]
        if prev not in _FRAME and prev not in _PREDICATES and prev not in descriptors and _stem(prev) not in verbs:
            event = (
                len(left) >= 3
                and left[0] in {"где", "когда"}
                and left[-2] in {"состоялась", "состоялся", "состоялось", "прошла", "проходила", "прошёл", "прошел", "прошло"}
                and prev.endswith(("а", "ие", "ия", "ок"))
            )
            if not event and not (len(left) == 2 and left[0] in {"who", "whom", "what", "кто", "что"} and prev.endswith(("ed", "s"))):
                return True
    if right:
        nxt = right[0]
        if nxt not in _FRAME and nxt not in _PREDICATES and nxt not in descriptors and _stem(nxt) not in verbs:
            # A transitive verb before the measured property can differ in direction.
            # Only nominate for an independent comparison, never a shortcut.
            quantity = "how" in left and ({"much", "many"} & set(left))
            if not (reviewed and quantity and len(right) >= 2 and right[1] in descriptors and "did" in left):
                return True
    return False


def _dimension(label: str) -> str:
    words = label.partition(" to ")[2].split()
    if words:
        for key, group in _DIMENSIONS.items():
            if words[-1] in group:
                return key
        if words[0] in _DIMENSIONS["time"]:
            return "time"
    return ""


def different_property(first: dict, second: dict) -> bool:
    """Prove disjoint properties for replay. An unfamiliar or competing label still needs revalidation."""
    a = _dimension(canonical_pair(first["goal"], first["relation"])[1])
    b = _dimension(canonical_pair(second["goal"], second["relation"])[1])
    return bool(a and b and a != b)


def _template(claim: dict) -> str:
    """A competing value in the same statement frame must not vanish behind a label change."""
    value = norm(claim.get("value", ""))
    statement = norm(claim.get("statement", ""))
    if not value or not contains(value, statement):
        return ""
    return re.sub(r"(?<!\w)" + re.escape(value) + r"(?!\w)", "{value}", statement).strip(".! ")


def comparable(card: dict, selected: list[dict]) -> bool:
    """Include alternatives for joint scrutiny only. Never assert equivalence here."""
    claim = card["claim"]
    relation = canonical_pair(claim["goal"], claim["relation"])[1]
    shape = _template(claim)
    dimension = _dimension(relation)
    for other in selected:
        peer = other["claim"]
        if norm(claim["subject"]) != norm(peer["subject"]) or norm(claim["period"]) != norm(peer["period"]):
            continue
        address = canonical_pair(peer["goal"], peer["relation"])[1]
        if dimension and _dimension(address) and dimension != _dimension(address):
            continue
        if shape and shape == _template(peer):
            return True
        if dimension and dimension == _dimension(address) and relation.rsplit(" ", 1)[0] == address.rsplit(" ", 1)[0]:
            return True
    return False


def narrow(cards: list[dict], requested: str) -> list[dict]:
    """When widening the relation for strict review, separate unrelated properties first."""
    if len(cards) < 2:
        return cards
    target = _dimension(requested)
    matched = [c for c in cards if target and _dimension(c["claim"]["relation"]) == target]
    if not matched:
        return cards
    return [c for c in cards if c in matched or comparable(c, matched)]
