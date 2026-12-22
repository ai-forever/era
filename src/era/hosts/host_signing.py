"""Owner-local host key and the HMAC signatures over host events and their receipts."""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import secrets

from ..foundation.autonomy_journal import canonical, digest
from ..foundation.runtime_io import read_owner_key


def provision_host_key(service_root: str | Path) -> Path:
    """Local owner setup only; not exposed as an MCP method."""
    root = Path(service_root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "host.key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(secrets.token_bytes(32))
    return path


def receipt_signature(key_path: str | Path, body: dict, receipt: dict) -> str:
    """Authenticate the event and its saved receipt with the owner's local key."""
    payload = ["era-host-receipt-v1", digest(body), receipt]
    return hmac.new(Path(key_path).read_bytes(), canonical(payload).encode(), hashlib.sha256).hexdigest()


def _event_signature(key: bytes, body: dict) -> str:
    return hmac.new(key, canonical(body).encode(), hashlib.sha256).hexdigest()


def sign_host_event(key_path: str | Path, body: dict) -> dict:
    """Sign the host event body for later verification by its owner's service."""
    return {"body": body, "signature": _event_signature(Path(key_path).read_bytes(), body)}


def verify_host_event(service_root: str | Path, signed: dict) -> dict:
    """Return the body of a host event signed with this service's key."""
    body = signed.get("body")
    key_path = Path(service_root) / "host.key"
    if not key_path.is_file() or not isinstance(body, dict):
        raise PermissionError("host_not_provisioned")
    if not hmac.compare_digest(_event_signature(key_path.read_bytes(), body), str(signed.get("signature", ""))):
        raise PermissionError("host_event_signature_invalid")
    return body


def owner_key_matches(expected_key_path: str | Path, owner_key_file: str | Path | None) -> bool:
    """Whether the owner-supplied key file holds the installation's 32-byte key."""
    expected = read_owner_key(expected_key_path)
    return owner_key_file is not None and len(expected) == 32 and hmac.compare_digest(expected, read_owner_key(owner_key_file))
