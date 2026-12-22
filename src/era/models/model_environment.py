"""Optional owner-provided environment for model keys, proxies and local Codex."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import shutil
from types import MappingProxyType


_environment: ContextVar[Mapping[str, str] | None] = ContextVar("era_model_environment", default=None)


def model_environment() -> Mapping[str, str]:
    """Read the configured model subprocess environment or the process environment by default."""
    explicit = _environment.get()
    return os.environ if explicit is None else explicit


@contextmanager
def use_model_environment(values: Mapping[str, str]) -> Iterator[None]:
    """Keep an immutable snapshot for this host scope; values are never persisted."""
    data = dict(values)
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in data.items()):
        raise ValueError("invalid_model_environment")
    if os.name == "nt":
        data = {(k.upper()): v for k, v in data.items()}
    token = _environment.set(MappingProxyType(data))
    try:
        yield
    finally:
        _environment.reset(token)


def environment_value(name: str) -> str | None:
    """Read one variable from the selected environment using the platform’s case rules."""
    return model_environment().get(name.upper() if os.name == "nt" else name)


def existing_codex_home() -> Path | None:
    """Resolve the configured Codex home from the selected environment."""
    if path := environment_value("CODEX_HOME"):
        return Path(path)
    if _environment.get() is None:
        return Path.home() / ".codex"
    if path := environment_value("USERPROFILE" if os.name == "nt" else "HOME"):
        return Path(path) / ".codex"
    return None


def find_model_executable(name: str) -> str | None:
    """Find the model executable using the selected environment’s search path."""
    if _environment.get() is None:
        return shutil.which(name)
    return shutil.which(name, path=environment_value("PATH") or "")
