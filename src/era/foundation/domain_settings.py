"""Operation-scoped settings for learning and verification."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class DomainSettings:
    """Capture only the three domain options; model credentials stay outside this context."""

    min_co_applied: str
    journal_evidence_chars: str
    practice_protocol: str

    @classmethod
    def from_environment(cls, env: Mapping[str, str]) -> "DomainSettings":
        """Resolve defaults without parsing unused settings or consuming other environment keys."""
        return cls(env.get("ERA_CONDENSE_MIN_CO") or "3", env.get("ERA_JOURNAL_EVIDENCE_CHARS") or "8000", env.get("ERA_PRACTICE_PROTOCOL", "addressed-v1"))


_CURRENT: ContextVar[DomainSettings | None] = ContextVar("era_domain_settings", default=None)


def current() -> DomainSettings:
    """Return the owner's selected options, or obtain them for a legacy direct caller."""
    selected = _CURRENT.get()
    if selected is not None:
        return selected
    from .config import process_domain_settings

    return DomainSettings.from_environment(process_domain_settings())


@contextmanager
def bind(settings: DomainSettings | None = None) -> Iterator[DomainSettings]:
    """Pin owner-selected settings across nested calls and restore the caller's context."""
    selected = settings if settings is not None else current()
    token = _CURRENT.set(selected)
    try:
        yield selected
    finally:
        _CURRENT.reset(token)
