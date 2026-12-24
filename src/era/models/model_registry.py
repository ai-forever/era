"""Model transports explicitly installed by a trusted embedding application."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
import re
from typing import Any

from .model_protocol import ModelTransport


@dataclass(frozen=True)
class ModelProvider:
    """One backend name, transport factory and owner-side option validator."""

    name: str
    factory: Callable[[dict[str, Any]], ModelTransport]
    option_names: frozenset[str] = frozenset()
    validate_options: Callable[[dict[str, Any]], None] | None = None


BUILTINS = ("openrouter", "codex", "openai-compatible")
_providers: ContextVar[tuple[ModelProvider, ...]] = ContextVar("era_model_providers", default=())


def provider_context() -> Context:
    """Capture only host-registered providers for a fresh network worker."""
    context = Context()
    context.run(_providers.set, _providers.get())
    return context


def backend_names() -> tuple[str, ...]:
    """List the built-in backend names followed by registered provider extensions."""
    return BUILTINS + tuple(provider.name for provider in _providers.get())


def registered_provider(name: str) -> ModelProvider | None:
    """Return the provider registered under this name in the current context."""
    return next((p for p in _providers.get() if p.name == name), None)


@contextmanager
def use_model_provider(provider: ModelProvider) -> Iterator[None]:
    """Bind the host's provider for this owner scope without loading code from a profile."""
    if (
        not isinstance(provider, ModelProvider)
        or not isinstance(provider.name, str)
        or not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", provider.name)
        or provider.name in backend_names()
        or not callable(provider.factory)
        or not isinstance(provider.option_names, frozenset)
        or any(not isinstance(key, str) or not key for key in provider.option_names)
        or provider.validate_options is not None
        and not callable(provider.validate_options)
    ):
        raise ValueError("invalid_model_provider_registration")
    token = _providers.set((*_providers.get(), provider))
    try:
        yield
    finally:
        _providers.reset(token)
