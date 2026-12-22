"""Shapes exchanged by the query task journal, selection preparation, and response packer."""

from collections.abc import Mapping
from typing import NotRequired, Required, TypedDict


class QueryLimits(TypedDict):
    """Persisted limits; a missing token cap is represented by None."""

    max_queries: int
    max_clarification_rounds: int
    max_response_budget: int | None
    max_total_response_tokens: int | None


class ObservedPredicate(TypedDict):
    """A fact or capability with the validity bound supplied by its approved source."""

    kind: str
    name: str
    value: str | float | int | bool | None
    expires_at: float


class EvidenceEntry(ObservedPredicate):
    """A predicate attached to a signed event and its receipt."""

    event_id: str
    receipt_sha256: str
    observed_at: float
    source_kind: str


class QueryTask(TypedDict):
    """State stored for one query task on its owning connection."""

    protocol_version: str
    session_id: str
    task_key: str
    task_id: str
    open_digest: str
    intent_sha256: str
    deadline: float
    limits: QueryLimits
    context_revision: int
    environment_revision: str
    evidence: dict[str, EvidenceEntry]
    state: str
    terminal_outcome: NotRequired[str]
    queries: int
    response_tokens: int


class QueryContext(TypedDict):
    """Public view of an open task and the currently captured predicates."""

    protocol_version: str
    task_id: str
    session_id: str
    task_key: str
    context_revision: int
    environment_revision: str
    facts: dict[str, object]
    capabilities: dict[str, bool]
    evidence_refs: list[str]
    deadline: float
    limits: QueryLimits
    state: str


class QueryRequest(TypedDict):
    """Immutable identifiers, constraints and worker claims bound to a single request digest."""

    protocol_version: str
    namespace: str
    session_id: str
    task_key: str
    request_id: str
    question: str
    context_revision: int
    deadline: float
    response_budget: int | None
    intent: dict[str, object] | None
    address: dict[str, object] | None
    worker_claims: dict[str, object] | None
    host_observation_refs: list[str]
    parent_query_id: str | None
    clarification_id: str | None


class PreparedQuery(TypedDict):
    """Reservation snapshot used by local selection, external finalization and replay."""

    request: QueryRequest
    request_digest: str
    query_id: str
    context: QueryContext
    rounds: int
    root_query_id: str | None
    now: float
    limit: int | None
    bounded: bool
    selection_context: dict[str, object]
    owner_token: NotRequired[str]
    original_question_sha256: NotRequired[str]
    original_worker_claims_sha256: NotRequired[str]


class DeliveryBundle(TypedDict):
    """An indivisible root together with the material needed to deliver it."""

    root: str
    members: list[str]
    coverage: list[str]


class CandidateMaterial(TypedDict):
    """Fields used by the packer; the source card may carry additional application fields."""

    body: str
    applicability: str
    valid_until: NotRequired[float | None]


class SelectedMaterial(TypedDict):
    """Only material identity and an optional answer role are needed to select bundle roots."""

    id: str
    role: NotRequired[str]


class SelectorProjection(TypedDict, total=False):
    """Bundle-specific fields supplied by selection when a complete closure is available."""

    delivery_bundles: list[DeliveryBundle]
    candidate_materials: dict[str, CandidateMaterial]
    materials: list[SelectedMaterial]
    selection_mode: str
    budget: dict[str, int | None]


class ResponseSize(TypedDict):
    """Exact cost of the sealed wire object plus the selected budget, if present."""

    limit_tokens: int | None
    charged_tokens: int
    estimate_type: str


class DeliveredMaterial(TypedDict):
    """Stable identity and body digest carried by materials in a prepared response."""

    id: str
    version: int
    body_sha256: NotRequired[str]
    source_material_sha256: NotRequired[str]


class WorkerResponse(TypedDict, total=False):
    """Fields the worker response packer reads or writes on the full and compact wire variants."""

    protocol_version: Required[str]
    query_id: Required[str]
    context_revision: Required[int]
    deadline: Required[float]
    environment_revision: Required[str]
    valid_until: Required[float]
    question_sha256: Required[str]
    response_sha256: str
    response_size: ResponseSize
    status: str
    outcome: str
    material_manifest: Required[list[dict[str, object]]]
    materials: list[DeliveredMaterial]
    required_checks: list[dict[str, object]]
    required_checks_schema: str
    clarifications: Required[list[dict[str, object]]]
    clarification_limit_reached: Required[bool]
    missing_facts: list[str]
    missing_capabilities: list[str]
    missing_intent: list[str]
    applicability: dict[str, str]
    coverage: list[str]
    coverage_gaps: list[str]
    coverage_scope: str
    budget: dict[str, object]
    stage_counts: dict[str, int]
    address_options: list[object]
    selection_diagnostics: Required[dict[str, object]]
    wire_schema: str
    catalog_sha256: str


def wire_object(value: Mapping[str, object]) -> dict[str, object]:
    """Expose the actual wire dictionary to existing serializers without copying its payload."""
    if not isinstance(value, dict):
        raise TypeError("query_wire_object_must_be_dict")
    return value
