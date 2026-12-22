"""Credential filtering for persisted operations and event details."""

from __future__ import annotations

import re
from typing import overload

from . import config

_SENSITIVE = re.compile(r"(?i)(api[_-]?key|authorization|password|secret|(?:access|refresh|id)[_-]?token|^token$|^cookie$)")


@overload
def safe(value: dict) -> dict: ...


@overload
def safe(value: list | tuple) -> list: ...


@overload
def safe(value: str) -> str: ...


@overload
def safe(value: int | float | None) -> int | float | None: ...


def safe(value: dict | list | tuple | str | int | float | bool | None) -> dict | list | str | int | float | bool | None:
    """Never persist configured credentials or explicit bearer/key fields."""
    if isinstance(value, dict):
        return {k: ("[redacted]" if _SENSITIVE.search(str(k)) else safe(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe(v) for v in value]
    if isinstance(value, str):
        value = config.redact_model_credentials(value)
        value = re.sub(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/-]+=*", r"\1 [redacted]", value)
        value = re.sub(r"\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{12,}", "[redacted]", value)
        value = re.sub(r"(?i)([a-z][a-z0-9+.-]{0,31}://)[^/\s@]+@", r"\1[redacted]@", value)
        value = re.sub(r"(?i)\b(password|api[_-]?key|token|secret|access_token|refresh_token)\s*=\s*[^\s&,;]+", r"\1=[redacted]", value)
    return value
