"""Validate remote identities and resolve current namespace grants."""

import json
import re
from pathlib import Path
from typing import Protocol
from .network_errors import RequestError
from .standalone_session import StandaloneSession
from ..storage.pg import PgConnection


class NetworkContext(Protocol):
    """Owner state used by guidance and directional sharing."""

    owner: StandaloneSession
    sid: str
    grants_path: str | Path
    db: PgConnection

    def _delivery(self, result: dict, situation: dict, *, guidance: bool = False) -> dict: ...
    def _validated_delivery(self, task: str, result: dict, *, guidance: str = "") -> dict: ...


def _label(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", value):
        raise RequestError(400, "invalid_identifier")
    return value


def authorize(grants_path: str | Path, fingerprint: str, namespace: str, permission: str) -> list[str]:
    # Read each time so atomic grant replacement takes effect on the next request.
    """Resolve the certificate fingerprint to client and agent identities after checking the namespace permission."""
    try:
        grants = json.loads(Path(grants_path).read_text("utf-8"))
        grant = grants["clients"].get(fingerprint)
        if (
            not isinstance(grant, dict)
            or namespace != grant.get("namespace")
            or not isinstance(grant.get("permissions"), list)
            or permission not in grant["permissions"]
            or (permission == "guidance" and "read" not in grant["permissions"])
        ):
            raise RequestError(403, "access_denied")
        return [_label(grant["client"]), _label(grant["agent"])]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise RequestError(403, "access_denied") from None
