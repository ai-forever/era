"""Canonical serialization and redaction for session journal records."""

from typing import overload

import re

from . import config
from .runtime_io import canonical as canonical, digest as digest


@overload
def cleaned(value: dict) -> dict: ...


@overload
def cleaned(value: list | tuple) -> list: ...


@overload
def cleaned(value: str) -> str: ...


@overload
def cleaned(value: int | float | None) -> int | float | None: ...


def cleaned(value: dict | list | tuple | str | int | float | bool | None) -> dict | list | str | int | float | bool | None:
    """Redact credentials before any durable storage, including opaque tool text."""
    if isinstance(value, dict):
        # Typed predicates such as ``authorization.valid`` carry observations,
        # not credentials. Redacting by substring destroys their boolean values.
        return {
            str(k): ("[redacted]" if re.fullmatch(r"(?i)(?:api[_ -]?key|authorization|password|secret|access[_ -]?token)", str(k)) else cleaned(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [cleaned(x) for x in value]
    if isinstance(value, str):
        value = config.redact_model_credentials(value)
        value = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+/-]+", "Bearer [redacted]", value)
        return re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "[redacted]", value)
    return value


def _label(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or "\x00" in value:
        raise ValueError("invalid_" + name)
    return value
