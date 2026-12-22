"""Lossless presentation of an approved public catalogue on exact task recurrence."""

from __future__ import annotations

import re

from . import host_steps

_WORDS = re.compile(r"[^\W_]+")
_OBSERVED = re.compile(r"Step [1-9][0-9]* ([a-z_]+\.[a-z_]+) \(HTTP 200, (?:dict|list)\)")


def _forms(word: str) -> set[str]:
    """Keep the original term. Permit ordinary English singular / plural matches."""
    if len(word) > 4 and word.endswith("ies"):
        return {word, word[:-3] + "y"}
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return {word, word[:-1]}
    return {word}


def _terms(text: str) -> set[str]:
    return {form for term in _WORDS.findall(text) if term.isascii() and term.isalpha() and len(term) >= 3 for form in _forms(term.lower())}


def present(text: str, catalogue: str, approved: str) -> str:
    """Sort only the enumerated names. Never alter the observations, scope or limits.

    The body has already passed capture, owner review and admission. No literal
    from the task enters the result. Name overlap grants no new applicability.
    """
    if not isinstance(text, str) or not text or not host_steps.valid_catalog(catalogue):
        return approved
    names = catalogue.split(",")
    app = names[0].partition(".")[0]
    glossary = f"The {app} catalogue listed these read operations: "
    prior, marker, tail = approved.partition(glossary)
    original = ", ".join(names)
    if not marker or not tail.startswith(original + ". ") or approved.count(glossary) != 1:
        return approved
    if prior and not prior.startswith("Observed nonempty reads in order: "):
        return approved
    observed = set(_OBSERVED.findall(prior))
    if not observed.issubset(names):
        return approved
    task = _terms(text)

    def order(name: str) -> tuple[int, int, int]:
        objects = name.partition(".")[2].partition("_")[2].split("_")
        shared = sum(bool(task & _forms(obj)) for obj in objects)
        return (-int(name in observed), -shared, len(objects) - shared if shared else 0)

    ordered = sorted(names, key=order)
    return prior + glossary + ", ".join(ordered) + tail[len(original) :]
