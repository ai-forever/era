"""Small, dependency-free contracts for session scope and public errors.

Success responses are deliberately not wrapped or rewritten: their exact hashes
are part of the query protocol. No helper here retries work or reads a ledger.
"""

from __future__ import annotations

import math
import re

from collections.abc import Collection, Mapping
from .terminal_actions import QUERY_ACTIONS, HostAction
from typing import Any
from ..foundation.failure_codes import CodedFailure, FailureAdvice, PUBLIC_COMPONENT_CODES, describe
from ..foundation.llm_errors import LLMError
from ..foundation.runtime_io import is_sha256


MAX_TASK_SECONDS = 60 * 60
# Codex role defaults; models/model_configuration.py applies the same names.
CODEX_DEFAULT_MODELS = {"fa": "gpt-6-astra", "worker": "gpt-6.1-sol"}
RECEIPT_SCHEMA = "era-query-operation-receipt-v1"
QUERY_ONLY_ACTIONS = frozenset(QUERY_ACTIONS)
_CODES = frozenset(
    {
        "internal_error",
        "transport_error",
        "protocol_error",
        "session_operation_failed",
        "unsupported_in_profile",
        "invalid_profile",
        "host_session_binding_required",
        "host_session_binding_mismatch",
        "host_project_binding_mismatch",
        "worker_credential_required",
        "worker_credential_invalid",
        "worker_credential_expired",
        "query_pending",
        "query_failed",
        "query_invalid",
        "query_unknown",
        "query_idempotency_conflict",
        "query_task_binding_mismatch",
        "query_task_not_opened",
        "query_task_not_running",
        "query_deadline_expired_or_extended",
        "query_budget_exhausted",
        "query_response_stale_requires_new_query",
        "stale_context_revision",
        "external_selection_failed",
        "fa_deadline_exceeded",
        "fa_provider_failure",
        "fa_reasoning_turn_limit",
        "fa_incomplete_inventory",
        "fa_context_would_omit_history",
        "insufficient_independent_reading_budget",
        "fa_catalog_changed_during_selection",
        "fa_catalog_admission_changed_during_selection",
        "invalid_fa_completion_receipt",
        "invalid_fa_provider_attempt_count",
        "invalid_fa_provider_dispatch_count",
        "invalid_fa_known_provider_attempt_count",
        "recovery_required",
        "query_operation_not_found",
        "session_not_activated",
        "session_deactivated",
        "query_operation_owner_changed",
        "query_recovery_proof_mismatch",
        "query_invalid_recovery_selection",
        "query_host_observations_pending",
        "unsupported_query_protocol",
        "llm_error",
        "network",
        "timeout",
        "configuration",
        "http_error",
        "rate_limit",
        "provider_error",
        "response_schema",
        "model_json",
        "boolean_schema",
        "empty_content",
        "budget",
        "budget_exceeded",
        "telemetry",
        "deadline",
        "call_limit",
        "token_limit",
        "cost_limit",
        "invalid_usage",
        "request_schema",
    }
)
_STATES = frozenset({"pending", "running", "completed", "failed", "unknown", "UNKNOWN", "recovery_required", "cancelled", "rejected", "not_found"})
_ACCOUNTING = frozenset(
    {
        "dispatch_outcome_not_yet_known",
        "failed_no_automatic_retry",
        "selection_completed",
        "local_selection_completed",
        "unknown",
        "held",
        "settled",
        "not_dispatched",
        "recovery_required",
    }
)
_ID = re.compile(r"^[\w.:/@+-]{1,512}$", re.UNICODE)


def _code(value: object, default: str = "session_operation_failed") -> str:
    return value if isinstance(value, str) and (value in _CODES or value in PUBLIC_COMPONENT_CODES) else default


def _number(value: object) -> bool:
    return value is None or (type(value) is int and value >= 0) or (type(value) is float and math.isfinite(value) and value >= 0)


def _member(value: object, choices: Collection[str]) -> bool:
    return isinstance(value, str) and value in choices


def safe_receipt(receipt: object) -> dict[str, Any] | None:
    """Project only protocol metadata; omit request text, traces and unknown keys.

    Unknown/missing costs stay null or absent, never inferred to be zero. The
    retry field can only remain false; a receipt is not authority to dispatch.
    """
    if not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA:
        return None
    out = {"schema": RECEIPT_SCHEMA, "automatic_retry_permitted": False}
    for key in ("operation_id", "query_id", "session_id", "task_key", "request_id", "namespace"):
        value = receipt.get(key)
        if isinstance(value, str) and _ID.fullmatch(value):
            out[key] = value
    if _member(receipt.get("state"), _STATES):
        out["state"] = receipt["state"]
    if "reason" in receipt:
        out["reason"] = _code(receipt["reason"], "external_selection_failed")
        if out["reason"] in ("fa_incomplete_inventory", "fa_reasoning_turn_limit", "insufficient_independent_reading_budget"):
            out["continuation"] = "new_query_with_address_or_literal"
        elif out["reason"] == "fa_context_would_omit_history":
            out["continuation"] = "new_query_with_shorter_input_or_larger_context"
    if _member(receipt.get("failure_kind"), {"retrieval", "validation", "transport", "recovery"}):
        out["failure_kind"] = receipt["failure_kind"]
    if _member(receipt.get("accounting_state"), _ACCOUNTING):
        out["accounting_state"] = receipt["accounting_state"]
    for key in ("dispatch_reserved", "outcome_unknown", "recovery_required"):
        if type(receipt.get(key)) is bool:
            out[key] = receipt[key]
    for key in ("logical_queries", "provider_attempts", "response_tokens"):
        if key in receipt and (receipt[key] is None or (type(receipt[key]) is int and receipt[key] >= 0)):
            out[key] = receipt[key]
    for key in ("actual_micro_usd", "held_micro_usd", "current_reserve_micro_usd", "full_cost_micro_usd"):
        if key in receipt and (receipt[key] is None or (type(receipt[key]) is int and receipt[key] >= 0)):
            out[key] = receipt[key]
    for key in ("response_sha256", "request_digest"):
        if is_sha256(receipt.get(key)):
            out[key] = receipt[key]
    counts = receipt.get("retrieval_counts")
    if isinstance(counts, dict):
        out["retrieval_counts"] = {
            k: counts[k]
            for k in ("provider_attempts", "addressing_model_requests", "logical_queries")
            if k in counts and (counts[k] is None or (type(counts[k]) is int and counts[k] >= 0))
        }
    return out


class SessionOperationError(RuntimeError):
    def __init__(self, code: str, *, receipt: object = None, outcome_unknown: bool = False) -> None:
        self.code = _code(code)
        self.receipt = safe_receipt(receipt)
        self.outcome_unknown = bool(outcome_unknown or (self.receipt or {}).get("outcome_unknown"))
        self.payload: dict[str, object] = {
            "error": self.code,
            "error_type": "session_operation",
            "reason": self.code,
            "retryable": False,
            "automatic_retry_permitted": False,
            "outcome_unknown": self.outcome_unknown,
        }
        if self.receipt is not None:
            self.payload["receipt"] = self.receipt
        super().__init__(self.code)


def error_payload(exc: BaseException) -> dict[str, Any]:
    """Return a safe error without inspecting arbitrary exception messages."""
    if isinstance(exc, SessionOperationError):
        return dict(exc.payload)
    receipt = safe_receipt(getattr(exc, "receipt", None))
    if receipt is not None:
        state = receipt.get("state", "")
        code = {
            "pending": "query_pending",
            "completed": "query_invalid",
            "failed": "query_failed",
            "unknown": "query_unknown",
            "UNKNOWN": "query_unknown",
            "recovery_required": "recovery_required",
        }.get(state, "session_operation_failed")
        unknown = state in {"pending", "unknown", "UNKNOWN", "recovery_required"}
        unknown = unknown or receipt.get("provider_attempts", None) is None
        return SessionOperationError(code, receipt=receipt, outcome_unknown=unknown).payload
    if isinstance(exc, LLMError):
        unknown = bool(exc.net_loss) or exc.error_type in {"network", "timeout", "provider_error", "http_error"}
        return SessionOperationError(_code(exc.error_type, "llm_error"), outcome_unknown=unknown).payload
    if isinstance(exc, CodedFailure):
        unknown = getattr(exc, "dispatch_started", False) or getattr(exc, "execution_state", "not_dispatched") != "not_dispatched"
        return SessionOperationError(_code(exc.code, "internal_error"), outcome_unknown=bool(unknown)).payload
    if type(exc) in (ValueError, PermissionError) and len(exc.args) == 1 and _code(exc.args[0], ""):
        return SessionOperationError(exc.args[0]).payload
    return SessionOperationError("internal_error", outcome_unknown=True).payload


def safe_error_payload(payload: object) -> dict[str, Any]:
    """Sanitize an RPC error while preserving its typed fields and receipt."""
    if not isinstance(payload, dict):
        return SessionOperationError("protocol_error", outcome_unknown=True).payload
    code = _code(payload.get("reason"), _code(payload.get("error_type"), _code(payload.get("error"))))
    result = SessionOperationError(code, receipt=payload.get("receipt"), outcome_unknown=payload.get("outcome_unknown", True) is not False).payload
    if _member(payload.get("error_type"), _CODES):
        result["error_type"] = payload["error_type"]
    for key in ("net_loss",):
        if type(payload.get(key)) is bool:
            result[key] = payload[key]
    if _member(payload.get("status"), {"paused", "failed", "pending", "unknown", "recovery_required"}):
        result["status"] = payload["status"]
    # Provider retryability is diagnostic, never permission to repeat a logical operation.
    if type(payload.get("retryable")) is bool:
        result["retryable"] = payload["retryable"]
    usage = payload.get("usage")
    if usage is None and "usage" in payload:
        result["usage"] = None
    elif isinstance(usage, dict):
        counts = ("calls", "attempts", "prompt_tokens", "completion_tokens", "tokens", "token_budget_used", "unknown_tokens_n", "unknown_cost_n")
        numbers = {k: usage[k] for k in counts if k in usage and (usage[k] is None or (type(usage[k]) is int and usage[k] >= 0))}
        numbers.update({k: usage[k] for k in ("known_cost_usd", "cost_usd", "remaining_s") if k in usage and _number(usage[k])})
        if type(usage.get("accounting_broken")) is bool:
            numbers["accounting_broken"] = usage["accounting_broken"]
        result["usage"] = numbers
    return result


def recovery_advice(payload: object) -> FailureAdvice:
    """Return recovery guidance for a remote error after sanitizing its public fields."""
    safe = safe_error_payload(payload)
    return describe(safe["reason"], unknown=safe["outcome_unknown"])


def require_bound_session(caller: object, args: object, session: object = None) -> dict:
    """Return the payload after verifying its session against the host binding.

    This does not authenticate an OS user or grant isolation from a same-user
    shell. The caller must already originate from the configured trusted host.
    """
    if not isinstance(caller, dict) or not isinstance(caller.get("session"), str) or not caller["session"]:
        raise SessionOperationError("host_session_binding_required")
    if not isinstance(args, dict) or args.get("session_id") != caller["session"]:
        raise SessionOperationError("host_session_binding_mismatch")
    if session is not None and (not isinstance(session, dict) or not caller.get("project") or caller["project"] != session.get("project_id")):
        raise SessionOperationError("host_project_binding_mismatch")
    return args


def require_action(action: object, *, query_only: bool, actions: Mapping[str, HostAction] = QUERY_ACTIONS) -> None:
    """Reject before constructing a backend; existing non-query callers opt out."""
    if type(query_only) is not bool:
        raise SessionOperationError("invalid_profile")
    if query_only and (not isinstance(action, str) or action not in actions or actions[action].profile != "query-only"):
        raise SessionOperationError("unsupported_in_profile")
