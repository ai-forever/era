"""Public failure categories and recovery guidance, independent of adapters."""

from __future__ import annotations

from enum import StrEnum
import re
from typing import TypedDict


class CodedFailure(RuntimeError):
    """Local component failure whose code may be projected through an allowlist."""

    code: str


class Recovery(StrEnum):
    READ_RECEIPT = "read_receipt"
    FIX_CONFIGURATION = "fix_configuration"
    REFRESH_TASK = "refresh_task"
    REQUEST_ACCESS = "request_access"
    CORRECT_INPUT = "correct_input"
    INSPECT = "inspect"


class FailureAdvice(TypedDict):
    code: str
    category: str
    recovery: Recovery
    automatic_retry_permitted: bool


_NETWORK = frozenset(
    {"network", "timeout", "transport_error", "model_transport_failure", "owner_operation_unavailable", "provider_error", "http_error", "rate_limit"}
)
_CONFIG = frozenset(
    {
        "configuration",
        "invalid_profile",
        "model_api_key_missing",
        "https_origin_required",
        "codex_executable_unavailable",
        "codex_login_in_dedicated_home_required",
        "model_backend_required",
        "openrouter_endpoint_mismatch",
    }
)
_ACCESS = frozenset(
    {
        "access_denied",
        "worker_credential_required",
        "worker_credential_invalid",
        "worker_credential_expired",
        "host_session_binding_required",
        "host_session_binding_mismatch",
        "host_project_binding_mismatch",
        "query_task_binding_mismatch",
        "unsupported_in_profile",
    }
)
_STALE = frozenset(
    {
        "query_response_stale_requires_new_query",
        "stale_context_revision",
        "query_task_not_running",
        "query_deadline_expired_or_extended",
        "query_catalog_changed_requires_new_query",
        "borrow_no_longer_valid",
    }
)
_CONFLICT = frozenset({"operation_conflict", "query_idempotency_conflict", "query_operation_owner_changed"})
_MODEL = frozenset(
    {
        "fa_provider_failure",
        "llm_error",
        "response_schema",
        "model_json",
        "empty_content",
        "invalid_model_request",
        "model_request_too_large",
        "model_deadline_exceeded",
    }
)
_CODE_TEXT = re.compile(r"[a-z][a-z0-9_.:-]{2,119}")
_SQLSTATE = re.compile(r"[0-9A-Z]{5}")
_PROVIDER_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def provider_error_code(body: object) -> str | None:
    """Pick a short machine code from a provider error body (`error.code`, `error.metadata.provider_error_code`, `error.type`).

    The message and every other field stay out: they can echo the request.
    """
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return None
    metadata = error.get("metadata")
    for candidate in (metadata.get("provider_error_code") if isinstance(metadata, dict) else None, error.get("code"), error.get("type")):
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            candidate = str(candidate)
        if isinstance(candidate, str) and _PROVIDER_CODE.fullmatch(candidate):
            return candidate
    return None


def error_detail(error: BaseException) -> str:
    """A short diagnostic that is safe to keep in a receipt: where it failed, never what the request said.

    It joins the HTTP status, a provider error code, a database SQLSTATE and the message when it is an Era code
    (lower-case snake case). Anything else is reduced to the exception class name.
    """
    parts: list[str] = []
    status = getattr(error, "status_code", None)
    if type(status) is int:
        parts.append(f"http_{status}")
    provider = getattr(error, "provider_code", None)
    if isinstance(provider, str) and _PROVIDER_CODE.fullmatch(provider):
        parts.append(provider)
    state = getattr(error, "sqlstate", None)
    if isinstance(state, str) and _SQLSTATE.fullmatch(state):
        parts.append("sqlstate_" + state)
    message = str(error)
    if _CODE_TEXT.fullmatch(message):
        parts.append(message)
    parts.append(type(error).__name__)
    return ":".join(dict.fromkeys(parts))[:200]


PUBLIC_COMPONENT_CODES = _NETWORK | _CONFIG | _ACCESS | _STALE | _CONFLICT | _MODEL


def describe(code: str, *, unknown: bool) -> FailureAdvice:
    """Describe an already sanitized error. Never grant a new dispatch."""
    if code in _ACCESS:
        category, recovery = "access", Recovery.REQUEST_ACCESS
    elif code in _CONFIG:
        category, recovery = "configuration", Recovery.FIX_CONFIGURATION
    elif code in _STALE:
        category, recovery = "task", Recovery.REFRESH_TASK
    elif code in _CONFLICT:
        category, recovery = "conflict", Recovery.READ_RECEIPT
    elif unknown or code in {"query_pending", "recovery_required", "query_unknown"}:
        category, recovery = "outcome_unknown", Recovery.READ_RECEIPT
    elif code in _NETWORK:
        category, recovery = "transport", Recovery.INSPECT
    elif code in _MODEL:
        category, recovery = "model", Recovery.INSPECT
    elif code in {"protocol_error", "unsupported_query_protocol", "request_schema", "invalid_usage"}:
        category, recovery = "input", Recovery.CORRECT_INPUT
    else:
        category, recovery = "operation", Recovery.INSPECT
    return {"code": code, "category": category, "recovery": recovery, "automatic_retry_permitted": False}
