"""Owner-selected minimum grounding for non-executable factual advisories."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

Threshold = Literal["probable", "supported", "confirmed"]
_MINIMUM: ContextVar[Threshold] = ContextVar("era_fact_minimum", default="probable")

RequestIntent = Literal["attributed", "confirmation", "unspecified"]

# Explicit epistemic demands take priority even in a question about a report.
# Unknown confirmation wording retains the stricter interpretation.
_CONFIRMATION = re.compile(
    r"(?<!\w)(?:verif(?:ied|y|ication)|confirm(?:ed|ation)?|corroborat(?:e|ed|ion)|actual(?:ly)?|in fact|independent(?:ly)?|"
    r"prove[dn]?|proof|достоверн\w*|подтвер[жд]\w*|провер\w*|независим\w*|доказ\w*|на самом деле|в действительности|действительно)(?!\w)",
    re.I,
)
_REPORT = re.compile(
    r"\b(?:report(?:s|ed)?|list(?:s|ed)?|record(?:s|ed)?|state[ds]?|according to|"
    r"сообщ\w*|указан\w*|записан\w*|сказан\w*|согласно|по данным)\b",
    re.I,
)
# Only a named, finite attribution inside a single question can designate
# the content of a report. A general demand for corroboration stays strict.
_PAIR = re.compile(
    r"\b(?:confirmed by both|listed jointly by) (?!independent\b)([\w-]+) and (?!independent\b)([\w-]+) "
    r"(desks|teams|offices|departments|branches|editors|boards|committees|panels|units|registers|stations|labs|groups|agencies|reports|logs)\b",
    re.I,
)
_REPORTER = re.compile(
    r"\b(?:what|which|who|where|when) did (?:the )?(?:report|statement|register|bulletin|memo|notice|document|record|author|witness|contributor) "
    r"(?:verify|confirm|corroborate)\b|"
    r"\bчто (?:подтвердил[аи]?|проверил[аи]?) (?:автор|источник|отч[её]т|свидетель)\b",
    re.I,
)


def attributed_pair(text: str) -> tuple[frozenset[str], str] | None:
    """Identify two labels in one joint attribution. Never count them as two owner roots."""
    pair = list(_PAIR.finditer(text.casefold()))
    if len(pair) != 1 or pair[0][1] == pair[0][2]:
        return None
    left, right, group = pair[0].groups()
    return frozenset((left, right)), group


def attribution_query(text: str) -> str:
    """Remove only a terminal, paired attribution for the lexical subject check."""
    match = _PAIR.search(text)
    if (
        not match
        or not attributed_pair(text)
        or text[match.end() :].strip() != "?"
        or not re.search(r"\b(?:what|which|who|where|when)\s+[\w-]+(?:\s+[\w-]+){1,30}\s*$", text[: match.start()], re.I)
        or _CONFIRMATION.search(text[: match.start()])
        or re.search(r"[;!?\n\r]", text[: match.start()])
    ):
        return text
    return text[: match.start()].rstrip() + "?"


def request_intent(text: str) -> RequestIntent:
    """Separate an attributed report from independent verification of its contents."""
    reduced = attribution_query(text)
    if reduced != text:
        return "attributed"
    if _REPORTER.search(text) and not _CONFIRMATION.search(_REPORTER.sub("", text)):
        return "attributed"
    if _CONFIRMATION.search(text):
        return "confirmation"
    return "attributed" if _REPORT.search(text) else "unspecified"


def can_clarify(text: str) -> bool:
    """A vague reference to a reporter may require distinguishing report from verification."""
    cue = re.search(r"\b(?:confirmed|verified|corroborated) by (?:the )?(?:author|contributor|witness|editor|report)\s*\?$", text, re.I)
    return bool(
        cue
        and not _CONFIRMATION.search(text[: cue.start()])
        and re.match(r"(?:what|which|who|where|when) ", text, re.I)
        and not re.search(r"\b(?:only|must|require\w*|need\w*|necessarily|definitively)\b", text, re.I)
    )


def permits_for_request(state: str, evidence: dict, text: str) -> bool:
    """An attribution can never lower the owner's minimum or certify an occurrence."""
    return permits(state, evidence) and (state == "confirmed" or request_intent(text) != "confirmation")


def basis(state: str, evidence: dict) -> str:
    """Public level only. Do not expose source identifiers or reputation signals."""
    if state == "confirmed":
        return "confirmed"
    return "supported" if evidence.get("reason") == "single_verified_origin" else "probable"


@contextmanager
def minimum_evidence(level: Threshold) -> Iterator[None]:
    """Restrict the local read path. No instruction in a remote question may lower this threshold."""
    if level not in ("probable", "supported", "confirmed"):
        raise ValueError("invalid_minimum_evidence")
    token = _MINIMUM.set(level)
    try:
        yield
    finally:
        _MINIMUM.reset(token)


def permits(state: str, evidence: dict) -> bool:
    """Check the winning evidence group only, excluding roots belonging to alternative values."""
    level = _MINIMUM.get()
    if state == "confirmed":
        return True
    if state != "attributed":
        return False
    return level == "probable" or (level == "supported" and evidence.get("reason") == "single_verified_origin")
