"""Declarations for host-bound actions exposed by the query-only MCP profile."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Callable


@dataclass(frozen=True)
class HostAction:
    """Names, wire fields, trusted profile and dispatcher of one host operation."""

    handler: str | Callable
    required: tuple[str, ...]
    optional: tuple[str, ...]
    description: str
    profile: str = "query-only"

    def invoke(self, service: object, payload: dict) -> object:
        """Call the declared host handler with the validated action payload."""
        unknown = set(payload).difference(self.required, self.optional)
        if unknown or not all(key in payload for key in self.required):
            raise TypeError("invalid_host_action_arguments")
        if callable(self.handler):
            return self.handler(service, **payload)
        return getattr(service, self.handler)(**payload)

    def input_schema(self) -> dict:
        """Describe the allowed required and optional arguments for this host action."""
        return {
            "type": "object",
            "required": list(self.required),
            "additionalProperties": False,
            "properties": {key: _field_schema(key, optional=key in self.optional) for key in (*self.required, *self.optional)},
        }


def _field_schema(key: str, *, optional: bool) -> dict:
    kind = "string"
    if key in {"context_revision", "version", "max_queries", "max_clarification_rounds", "response_budget", "max_response_budget", "max_total_response_tokens"}:
        kind = "integer"
    elif key == "deadline":
        kind = "number"
    elif key in {"intent", "address", "worker_claims", "response"}:
        kind = "object"
    elif key in {"host_observation_refs", "evidence_refs"}:
        return {"type": ["array", "null"] if optional else "array", "items": {"type": "string"}}
    nullable = optional and key in {
        "response_budget",
        "max_response_budget",
        "max_total_response_tokens",
        "intent",
        "address",
        "worker_claims",
        "parent_query_id",
        "clarification_id",
        "request_id",
    }
    return {"type": [kind, "null"] if nullable else kind}


def _query(method: str, required: str, optional: str, description: str) -> HostAction:
    return HostAction(method, tuple(required.split()), tuple(optional.split()), description)


QUERY_ACTIONS = MappingProxyType(
    {
        "status": _query("status", "session_id", "", "session_id. Inspect the bound session and its existing tasks; no model call."),
        "open_task_v2": _query(
            "open_task_v2",
            "session_id task_key text deadline",
            "max_queries max_clarification_rounds max_response_budget max_total_response_tokens",
            "session_id, task_key, text, deadline. Open a new objective; text is the actual task, not a request to print Era metadata. deadline is the original absolute Unix time in seconds. Optional max_queries, max_clarification_rounds, max_response_budget, max_total_response_tokens may only tighten host-approved limits.",
        ),
        "context_v2": _query(
            "context_v2",
            "session_id task_key",
            "",
            "session_id, task_key. Read the current context_revision and deadline before a query; do not invent verified facts or capabilities.",
        ),
        "query_v2": _query(
            "query_v2",
            "session_id task_key request_id question context_revision deadline",
            "response_budget intent address worker_claims host_observation_refs parent_query_id clarification_id protocol_version",
            "session_id, task_key, request_id, question, context_revision, deadline. Ask for relevant experience using the current context revision and original deadline. request_id identifies one logical question. Optional response_budget, intent, address, worker_claims, host_observation_refs, parent_query_id, clarification_id; intent/address/worker_claims are JSON objects, host_observation_refs contains only actual host-issued IDs. For a clarification, use the returned query_id and clarification_id and state the clarified task intent. Omit optional budgets unless the host supplied them.",
        ),
        "query_validity_v2": _query(
            "query_validity_v2",
            "session_id task_key query_id",
            "",
            "session_id, task_key, query_id. Check whether a saved response is still current before relying on its applicability.",
        ),
        "query_reference_v2": _query(
            "query_reference_v2",
            "session_id task_key query_id",
            "",
            "session_id, task_key, query_id. Get an already-delivered historical procedure if available. It is not current authorization; applicability must be checked again.",
        ),
        "record_query_delivery_v2": _query(
            "record_query_delivery_v2",
            "session_id task_key query_id event_id response",
            "level",
            'session_id, task_key, query_id, event_id, response. response must be the exact returned query response. The only allowed level is "prepared"; this does not prove that a model saw or used it.',
        ),
        "query_effect_v2": _query(
            "query_effect_v2",
            "session_id task_key query_id event_id material_id version claim",
            "evidence_refs",
            "session_id, task_key, query_id, event_id, material_id, version, claim; optional evidence_refs. Record an unverified application claim for an exact returned material/version. Host evidence IDs must already exist; a claim is not verified success or reputation credit.",
        ),
        "close_query_task_v2": _query(
            "close_query_task_v2",
            "session_id task_key event_id",
            "outcome",
            'session_id, task_key, event_id; optional outcome: "success", "failure", "unknown" (default), or "interrupted". Close only this task; the outcome is a claim, not a verified grade.',
        ),
        "query_task_status_v2": _query(
            "query_task_status_v2", "session_id task_key", "", "session_id, task_key. Read task state, including after closure; does not reopen it."
        ),
        "query_status_v2": _query(
            "query_status_v2",
            "session_id task_key",
            "request_id",
            "session_id, task_key; optional request_id. Inspect saved operations after interruption or an uncertain response; does not call a model.",
        ),
        "query_receipt_v2": _query(
            "query_receipt_v2",
            "session_id task_key request_id",
            "",
            "session_id, task_key, request_id. Read retained operation metadata; this receipt is not fresh guidance or a task answer.",
        ),
        "reconcile_query_v2": _query(
            "reconcile_query_v2",
            "session_id task_key",
            "request_id",
            "session_id, task_key; optional request_id. Recover only an exact saved selection from the local journal. Never redispatches a model request; unresolved outcomes remain unresolved.",
        ),
        "checkpoint": _query(
            "checkpoint",
            "session_id event_id turn_id",
            "task_key",
            "session_id, event_id, turn_id; optional task_key. Record a checkpoint without finishing the task.",
        ),
        "interrupt": _query(
            "interrupt",
            "session_id event_id",
            "task_key reason",
            "session_id, event_id; optional task_key, reason. Interrupt the specified task; an already admitted model call may still finish.",
        ),
        "reconcile": _query(
            "reconcile",
            "session_id",
            "task_key",
            "session_id; optional task_key. Inspect/recover local journal state; not provider reconciliation or permission to retry.",
        ),
        "off": _query(
            "off",
            "session_id",
            "",
            "session_id. Disable the bound session when the host requests it; pending calls may still settle. Reactivation is host-only.",
        ),
    }
)
