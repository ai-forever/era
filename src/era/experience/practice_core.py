"""Protocol constants, canonical hashing and the error type of addressed practice reports."""

from __future__ import annotations

import json

from ..foundation import domain_settings
from ..foundation.runtime_io import canonical as canonical, digest

PROTOCOL = "addressed-v1"


CAUSES = {
    "none",
    "artifact_rule",
    "outdated_knowledge",
    "wrong_address",
    "missing_observation",
    "wrong_application",
    "missing_dependency",
    "external_failure",
    "insufficient_evidence",
}


def protocol(value: str | None = None) -> str:
    """Return the configured practice protocol and reject unknown protocol names."""
    value = value or domain_settings.current().practice_protocol
    if value not in ("legacy", PROTOCOL):
        raise ValueError("unsupported practice protocol")
    return value


def content_hash(artifact: dict) -> str:
    """Bind the artifact version, content, preconditions and beacon contract into a stable digest."""
    beacon = artifact.get("beacon")
    if beacon is None:
        beacon = json.loads(artifact.get("beacon_json") or "{}")
    return digest({k: artifact.get(k) for k in ("id", "version", "kind", "title", "body", "preconditions")} | {"beacon": beacon})


class InvalidApplicationReport(ValueError):
    """Correctable input rejected before it can be staged or scored."""

    def __init__(self, field: str, code: str, detail: str) -> None:
        self.field, self.code, self.detail = field, code, detail
        super().__init__(f"{field}: {detail}")
