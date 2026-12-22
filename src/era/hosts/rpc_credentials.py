"""Owner-issued query credentials. Not same-OS-user file/process isolation."""

from __future__ import annotations
from collections.abc import Mapping

import base64
import hashlib
import hmac
import json
import math
import secrets
import time
from ..foundation.runtime_io import canonical

SCHEMA = "era-worker-rpc-credential-v1"
PREFIX = "era-worker-v1."
FIELDS = {"schema", "namespace", "client", "session", "project", "expires_at", "nonce"}


def _valid(body: object, namespace: str) -> bool:
    if not isinstance(body, dict) or set(body) != FIELDS or body["schema"] != SCHEMA or body["namespace"] != namespace:
        return False
    for key, limit in (("namespace", 128), ("client", 64), ("session", 64), ("project", 128)):
        value = body[key]
        if not isinstance(value, str) or not value or len(value) > limit or any(ord(c) < 32 for c in value):
            return False
    return (
        type(body["expires_at"]) in (int, float)
        and math.isfinite(body["expires_at"])
        and isinstance(body["nonce"], str)
        and len(body["nonce"]) == 32
        and all(c in "0123456789abcdef" for c in body["nonce"])
    )


def issue(owner_token: str, namespace: str, caller: dict, ttl_seconds: int = 3600) -> tuple[str, dict]:
    """Issue a time-limited credential bound to the namespace and caller identity."""
    if (
        not owner_token
        or not isinstance(caller, dict)
        or set(caller) != {"client", "session", "project"}
        or type(ttl_seconds) is not int
        or not 1 <= ttl_seconds <= 86400
    ):
        raise ValueError("invalid_worker_credential_request")
    body = {"schema": SCHEMA, "namespace": namespace, **caller, "expires_at": time.time() + ttl_seconds, "nonce": secrets.token_hex(16)}
    if not _valid(body, namespace):
        raise ValueError("invalid_worker_credential_identity")
    payload = base64.urlsafe_b64encode(canonical(body).encode()).decode().rstrip("=")
    signature = hmac.new(owner_token.encode(), (PREFIX + payload).encode(), hashlib.sha256).hexdigest()
    return PREFIX + payload + "." + signature, body


def verify(token: str, owner_token: str, namespace: str) -> dict | None:
    """Return the verified credential claims, or None when the credential is invalid."""
    if not owner_token or not isinstance(token, str) or not token.startswith(PREFIX) or len(token) > 8192 or not token.isascii():
        return None
    try:
        payload, signature = token[len(PREFIX) :].rsplit(".", 1)
        expected = hmac.new(owner_token.encode(), (PREFIX + payload).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        body = json.loads(base64.b64decode(payload + "=" * (-len(payload) % 4), altchars=b"-_", validate=True))
        if not _valid(body, namespace) or time.time() >= body["expires_at"]:
            return None
        return body
    except (ValueError, UnicodeError):
        return None


def caller_from(body: dict, headers: Mapping[str, str]) -> dict[str, str]:
    """Reconcile the credential identity with any caller headers before dispatch."""
    caller = {key: body[key] for key in ("client", "session", "project")}
    for header, name in (("X-Era-Client", "client"), ("X-Era-Session", "session"), ("X-Era-Project", "project")):
        given = headers.get(header)
        if given is not None and given != caller[name]:
            raise PermissionError("host_session_binding_mismatch" if name != "project" else "host_project_binding_mismatch")
    return caller


def authorize_rpc(body: dict, caller: dict) -> dict:
    """Validate the RPC action and session binding before returning its payload."""
    from ..experience.memory_readiness import strict_json
    from .session_contracts import require_action, require_bound_session

    if not isinstance(body, dict) or body.get("tool") != "era_session" or not isinstance(body.get("args"), dict):
        raise PermissionError("unsupported_in_profile")
    args = body["args"]
    require_action(args.get("action"), query_only=True)
    if set(args) - {"action", "payload"} or not isinstance(args.get("payload", "{}"), str):
        raise PermissionError("unsupported_in_profile")
    payload = strict_json(args.get("payload", "{}"))
    require_bound_session(caller, payload)
    # The binding validator accepts several caller representations, but the
    # session tool accepts an object payload only.
    assert isinstance(payload, dict)
    return payload
