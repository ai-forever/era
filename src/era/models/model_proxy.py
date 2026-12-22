"""Explicit HTTP proxy selection; proxy credentials stay in the environment."""

from __future__ import annotations

import re
from urllib.parse import urlsplit
from .model_environment import environment_value


def _validate_url(value: object, *, credentials: bool) -> None:
    if not isinstance(value, str) or not value or len(value) > 4096 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("model_proxy_url_invalid")
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or "?" in value
            or "#" in value
            or "\\" in value
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError()
    except ValueError:
        raise ValueError("model_proxy_url_invalid") from None
    if not credentials and (parsed.username is not None or parsed.password is not None):
        raise ValueError("model_proxy_credentials_require_env")


def validate_proxy_options(options: dict) -> None:
    """Validate persisted options without reading secrets or opening connections."""
    if "proxy_url" in options and "proxy_env" in options:
        raise ValueError("model_proxy_options_conflict")
    if "proxy_url" in options:
        _validate_url(options["proxy_url"], credentials=False)
    if "proxy_env" in options:
        name = options["proxy_env"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name):
            raise ValueError("model_proxy_env_invalid")


def resolve_proxy(options: dict) -> tuple[str | None, str]:
    """Resolve only the explicitly selected proxy; never fall back to direct."""
    validate_proxy_options(options)
    if "proxy_url" in options:
        return options["proxy_url"], "explicit"
    if "proxy_env" in options:
        value = environment_value(options["proxy_env"])
        if not value:
            raise ValueError("model_proxy_env_missing")
        _validate_url(value, credentials=True)
        return value, "environment"
    return None, "direct"
