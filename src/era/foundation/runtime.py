"""Carry the calling client, session and project into execution and durable events."""

from __future__ import annotations

import contextvars

_EMPTY = {"client": "", "session": "", "project": ""}
_caller: contextvars.ContextVar[dict] = contextvars.ContextVar("era_caller", default=_EMPTY)


def set_caller(info: dict) -> contextvars.Token:
    """Bind the client, session and project tags and return a token for restoration."""
    return _caller.set(
        {
            "client": str(info.get("client", ""))[:64],
            # These are identity inputs. Keep the complete values validated by
            # the owner, including the 72-character network session binding.
            "session": str(info.get("session", "")),
            "project": str(info.get("project", "")),
        }
    )


def reset_caller(token: contextvars.Token) -> None:
    """Restore the caller context identified by the original token."""
    _caller.reset(token)


def caller() -> dict:
    """Return a copy of the active client, session and project tags."""
    return dict(_caller.get())
