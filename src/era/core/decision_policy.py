"""Owner-only policy for resolving semantic objections in factual, read-only memory."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from . import read_paraphrase, fact_binding

Mode = Literal["soft", "strict"]
_MODE: ContextVar[Mode] = ContextVar("era_decision_policy", default="soft")


def answer_kind(answer: object) -> Literal["unknown", "decline", "content"]:
    """Classify a complete control message before role calls, never a substring."""
    if isinstance(answer, str):
        word = fact_binding.norm(answer).replace("’", "'").replace("‘", "'").rstrip(" .!?…。！？")
        if word in {"unknown", "i don't know", "i do not know", "не знаю", "неизвестно", "нет ответа"}:
            return "unknown"
        if word in {"decline", "skip", "i decline", "i refuse", "отказ", "отказываюсь", "пропустить", "я отказываюсь"}:
            return "decline"
    return "content"


def declined(answer: object) -> bool:
    """An explicit refusal always ends the interview. Soft also stops on absence."""
    kind = answer_kind(answer)
    return kind == "decline" or (kind == "unknown" and not is_strict())


def neutral_answer(answer: object) -> bool:
    """Distinguish lack of information from an explicit withdrawal or refusal."""
    return is_strict() and answer_kind(answer) == "unknown"


def is_strict() -> bool:
    """Read the local operator decision, never the contents of a model or worker request."""
    return _MODE.get() == "strict"


@contextmanager
def decision_mode(mode: Mode) -> Iterator[None]:
    """Apply a scoped read arbitration policy. Soft remains the default in every new thread."""
    if mode not in ("soft", "strict"):
        raise ValueError("invalid_decision_mode")
    token = _MODE.set(mode)
    try:
        with read_paraphrase.semantic_review(enabled=mode == "strict"):
            yield
    finally:
        _MODE.reset(token)
