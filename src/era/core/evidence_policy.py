"""Owner-selected minimum grounding for non-executable factual advisories."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

Threshold = Literal["probable", "supported", "confirmed"]
_MINIMUM: ContextVar[Threshold] = ContextVar("era_fact_minimum", default="probable")

# A reader can require stronger substantiation, never relax the owner's threshold.
_CONFIRMATION = re.compile(
    r"(?<!\w)(?:verified|independently confirmed|confirmed|corroborated|actually|in fact|"
    r"достоверн\w*|подтвержд\w*|проверенн\w*|на самом деле|в действительности|действительно)(?!\w)",
    re.I,
)


def permits_for_request(state: str, evidence: dict, text: str) -> bool:
    """A positive semantic check does not supply independent evidence of occurrence."""
    return permits(state, evidence) and (state == "confirmed" or not _CONFIRMATION.search(text))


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
