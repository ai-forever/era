"""Check redundant report identity against the read itself, never against invented task facts."""

from __future__ import annotations

import re

from . import fact_binding, fact_lookup
from .fact_journal import ScopeDecision as ScopeDecision, assess as assess

# Earlier encoders copied a description of the observation into a Boolean reader
# prerequisite. A statement that restricts a source, an actor or a permission is
# deliberately outside this grammar. All stored requirements remain immutable.
_ATTRIBUTION = re.compile(
    r"(?:(?:a |the )?(?:question|query) concerns (?:this|the) same event(?: and (?:its )?participants)?"
    r",? within (?:the scope of )?the (?:supplied )?(?:account|report|passage)|"
    r"(?:during|on) review of the (?:submitted|supplied) (?:account|passage|report)\. "
    r"this describes the (?:observation|citation) only)\.?"
)
_EVENT = re.compile(
    r"(?:the )?(?:question|query) concerns the same (?P<topic>[a-z]+(?: [a-z]+){0,6}?)"
    r"(?: event)?(?: and (?:its )?participants)? within (?:the scope of )?the supplied (?:account|report|passage)"
)
_FUNCTION_WORDS = frozenset(
    "the a an as in of on at to and by from his her its their this that which what when who whom how where much many "
    "did does is was were has have do with for".split()
)
_QUALIFIERS = re.compile(
    r"\b(?:or|if|unless|without|only|no|not|never|except|after|before|current|valid|active|latest|previous|"
    r"access|permission|authorized|authorization|approved|approval|verified|confirmed|consent|available|"
    r"owner|caller|reader|user|account|document|source|evidence|trusted|identity|policy|id|status)\b"
)


def _terms(text: str) -> set[str]:
    # Match inflection only. No domain dictionary or implicit synonyms.
    return {re.sub(r"(?<=[a-z]{3})(?:ed|ing|ment|s)$", "", w) for w in re.findall("[a-z]+", fact_binding.norm(text))}


def identity_ids(card: dict, meta: dict, task: dict, statement: str) -> set[str]:
    """Return only the IDs proved by a specific event lookup or incoming statement.

    This is not a general predicate evaluator. Unknown labels, explicit access
    conditions and unbound roles must still go through the ordinary checks.
    """
    if not task or not meta.get("claim") or meta.get("dependencies") or meta.get("channel_evidence") or meta["address"]["constraints"]:
        return set()
    claim = fact_binding.bound(card, meta)
    when = card["body"].splitlines()[2].removeprefix("when: ")
    if not _ATTRIBUTION.fullmatch(fact_binding.norm(when)):
        return set()
    text = statement or task["envelope"]["text"]
    if (
        not fact_binding.contains(claim["subject"].replace("’", "'"), text.replace("’", "'"))
        or claim["period"]
        and not fact_binding.contains(claim["period"], text)
    ):
        return set()
    if not statement:
        state, selected, _ = fact_lookup.select([dict(card, claim=claim)], task["situation"], text)
        if state != "selected" or len(selected) != 1:
            return set()
    # Restrict the identity check to an unqualified event named in both texts
    # and anchored to the directed target. A shared noun alone is insufficient.
    subject = _terms(claim["subject"])
    target = _terms(claim["relation"].partition(" to ")[2])
    if not target or not subject:
        return set()
    described = _terms(claim["statement"])
    requested = _terms(text)
    shared = described & requested
    # A legacy event label can use a nominal form from the stored address.
    # Require the actual predicate in both texts and no unmatched qualification.
    unbound = requested - described - _FUNCTION_WORDS
    anchors = shared - subject - _FUNCTION_WORDS - _terms(claim["value"])
    event = set()
    ids = set()
    for c in meta["pre"]:
        m = _EVENT.fullmatch(c["fact"])
        if not m or c["op"] != "eq" or c["value"] is not True:
            continue
        topic = m["topic"]
        tokens = _terms(topic)
        if _QUALIFIERS.search(topic) or not tokens & target or not tokens - subject or not tokens <= target | anchors:
            return set()
        if not tokens <= shared and (unbound or not anchors - tokens):
            return set()
        event.update(tokens)
        ids.add(c.get("id", c["fact"]))
    if not event:
        return set()
    for c in meta["pre"]:
        label = c["fact"]
        if c["op"] != "eq" or c["value"] != claim["subject"] or not re.fullmatch(r"[a-z]+(?: [a-z]+){1,5}", label) or _QUALIFIERS.search(label):
            continue
        terms = _terms(label)
        if terms & subject and terms & event and terms <= subject | event and terms <= shared:
            ids.add(c.get("id", c["fact"]))
    return ids
