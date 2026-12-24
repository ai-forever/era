"""Owner-only policy for resolving semantic objections in factual, read-only memory."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import Literal

from . import fact_binding

_SEMANTIC: ContextVar[bool] = ContextVar("era_semantic_read", default=False)


@contextmanager
def semantic_review(enabled: bool = True) -> Iterator[None]:
    """Permit final FA arbitration only for the owner's non-executable fact lookup."""
    token = _SEMANTIC.set(enabled is True)
    try:
        yield
    finally:
        _SEMANTIC.reset(token)


MemoryMode = Literal["bastion", "anarchy", "solo"]
# Former decision_mode spellings remain for pre-upgrade callers only.
Mode = Literal["bastion", "anarchy", "solo", "soft", "strict"]
_MODE: ContextVar[Mode] = ContextVar("era_decision_policy", default="bastion")


def explicit_bastion() -> bool:
    """True for an active, mode-aware owner, excluding legacy strict/soft calls."""
    return copy_context().get(_MODE) == "bastion"


def memory_mode(value: str | None = None) -> MemoryMode:
    """Parse only the three owner-facing modes. A client cannot supply one."""
    if value is None:
        value = _MODE.get()
        if value in ("strict", "soft"):
            return "bastion"
    if not isinstance(value, str) or value.casefold() not in ("bastion", "anarchy", "solo"):
        raise ValueError("invalid_memory_mode")
    from typing import cast

    return cast(MemoryMode, value.casefold())


def answer_kind(answer: object) -> Literal["unknown", "decline", "content"]:
    """Classify a complete control message before role calls, never a substring."""
    if isinstance(answer, str):
        word = fact_binding.norm(answer).replace("’", "'").replace("‘", "'").rstrip(" .!?…。！？")
        if word in {
            "unknown",
            "i don't know",
            "i do not know",
            "i cannot answer",
            "i can't answer",
            "no information",
            "no data",
            "unable to answer",
            "no further information",
            "insufficient information",
            "i don't have that information",
            "cannot answer",
            "не могу уточнить",
            "данных нет",
            "невозможно ответить",
            "не располагаю информацией",
            "больше данных нет",
            "не могу предоставить дополнительные данные",
            "не знаю",
            "я не знаю",
            "неизвестно",
            "нет ответа",
            "не могу ответить",
            "я не могу ответить",
            "ответить не могу",
            "нет данных",
            "недостаточно данных",
            "нет информации",
            "нет новых данных",
            "нет дополнительных данных",
            "больше ничего не знаю",
        }:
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
    return _MODE.get() in ("bastion", "strict")


@contextmanager
def decision_mode(mode: Mode) -> Iterator[None]:
    """Pin owner policy for this scope. New owners default to Bastion."""
    if mode not in ("soft", "strict"):
        mode = memory_mode(mode)
    token = _MODE.set(mode)
    try:
        with semantic_review(enabled=is_strict()):
            yield
    finally:
        _MODE.reset(token)
