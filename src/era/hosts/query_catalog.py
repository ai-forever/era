"""Local selection and current admission of an owner-published query source."""

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import time

from ..foundation.autonomy_journal import digest
from ..core.card_contract import validate_query_catalog
from ..foundation.operation_metrics import stage
from era.retrieval.query_selection import select_query

CATALOG_SCHEMA = "era-query-catalog-v2"


@dataclass(frozen=True)
class _Admission:
    namespace: str | None
    content_hash: bytes | None
    checked_at: float
    next_change: float
    catalog_digest: str
    allowed: frozenset


class QueryCatalogBackend:
    """Read an owner-reviewed catalog. Every release checks its current exact bytes."""

    def __init__(self, path: str | Path, namespace: str | None = None) -> None:
        self.path = Path(path)
        self.namespace = namespace
        self._admission: _Admission | None = None

    def _read_bytes(self) -> bytes | None:
        with stage("catalog_read"):
            try:
                return self.path.read_bytes()
            except FileNotFoundError:
                return None

    def _check(
        self, raw: bytes | None, content_hash: bytes | None, namespace: str | None, now: float, *, selecting: bool = False
    ) -> tuple[dict, dict, _Admission]:
        catalog: dict = {"schema": CATALOG_SCHEMA, "revision": "absent", "cards": []}
        admitted: dict = {"cards": [], "rejections": {}, "source_count": 0, "admitted_count": 0}
        if raw is not None:
            with stage("catalog_parse", bytes=len(raw)):
                catalog = json.loads(raw.decode("utf-8-sig"))
            if selecting and (
                not isinstance(catalog, dict)
                or catalog.get("schema") != CATALOG_SCHEMA
                or not isinstance(catalog.get("revision"), str)
                or not isinstance(catalog.get("cards"), list)
                or len(catalog["cards"]) > 8192
            ):
                raise ValueError("invalid_query_catalog")
            with stage("catalog_validate"):
                admitted = validate_query_catalog(catalog, namespace=namespace, now=now)
        # Cards not yet valid may become readable. A backwards wall-clock change
        # also invalidates this proof, including the built_as_of constraint.
        next_change = min(
            (value for card in catalog["cards"] for key in ("valid_from", "valid_until") if (value := card.get(key)) is not None and value > now),
            default=math.inf,
        )
        admission = _Admission(namespace, content_hash, now, next_change, digest(catalog), frozenset((c["id"], c["version"]) for c in admitted["cards"]))
        self._admission = admission
        return catalog, admitted, admission

    def select(
        self,
        *,
        question: str,
        intent: dict | None,
        facts: dict | None,
        capabilities: dict[str, bool | None] | list[str] | tuple[str, ...] | None,
        address: dict | None,
        budget: int | dict | None,
    ) -> dict:
        """Select applicable material from the current admitted revision under the supplied query budget."""
        raw = self._read_bytes()
        content_hash = hashlib.sha256(raw).digest() if raw is not None else None
        catalog, admitted, admission = self._check(raw, content_hash, self.namespace, time.time(), selecting=True)
        with stage("catalog_select", rows=len(admitted["cards"])):
            result = select_query(admitted["cards"], question, intent=intent, facts=facts, capabilities=capabilities, address=address, budget=budget)
        if admitted["source_count"] and not admitted["admitted_count"]:
            result["outcome"] = "no_applicable_knowledge"
        selected = {m["id"] for m in result.get("materials", [])}
        expirations = [c["valid_until"] for c in admitted["cards"] if c["id"] in selected and c.get("valid_until") is not None]
        return {
            **result,
            "catalog_revision": catalog["revision"],
            "catalog_sha256": admission.catalog_digest,
            "catalog_admission_rejections": admitted["rejections"],
            "catalog_source_count": admitted["source_count"],
            "catalog_admitted_count": admitted["admitted_count"],
            "catalog_valid_until": min(expirations) if expirations else None,
        }

    def validate_response(self, response: dict) -> None:
        """Recheck the response against the current admitted catalog revision and material versions."""
        raw = self._read_bytes()
        content_hash = hashlib.sha256(raw).digest() if raw is not None else None
        now, namespace = time.time(), self.namespace
        admission = self._admission
        if (
            admission is None
            or admission.namespace != namespace
            or admission.content_hash != content_hash
            or not admission.checked_at <= now < admission.next_change
        ):
            _, _, admission = self._check(raw, content_hash, namespace, now)
        if admission.catalog_digest != response.get("catalog_sha256"):
            raise PermissionError("query_catalog_changed_requires_new_query")
        if any((m["id"], m["version"]) not in admission.allowed for m in response["material_manifest"]):
            raise PermissionError("query_catalog_material_expired_or_revoked")
