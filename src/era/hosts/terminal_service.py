"""Query-only service for terminal hosts."""

from __future__ import annotations
from collections.abc import Mapping
from era.hosts.terminal_actions import HostAction

from pathlib import Path


from .terminal_actions import QUERY_ACTIONS
from ..experience.memory_readiness import strict_json
from .query_service import JournalOnlyBackend
from .session_contracts import require_action, require_bound_session

from .task_scoped_fa import TaskScopedFA, _CompletionFactory
from .terminal_query_service import TerminalQueryService


def create_service(config: dict, *, completion_factory: _CompletionFactory | None = None) -> TerminalQueryService:
    """Construct explicitly; validation precedes DB access, models stay idle."""
    from ..foundation.runtime_io import external_path
    from .terminal_profile import runtime_settings_report, assert_configuration_idle, check_query_profile, host_key_matches

    root = check_query_profile(config)
    for field in ("memory_path", "memory_pointer_path"):
        if config.get(field) and not external_path(config[field]).is_relative_to(root):
            raise ValueError("configured_path_outside_data_root")
    key = Path(config["host_key_path"])
    if not host_key_matches(config) or not key.is_file() or key.stat().st_size != 32:
        raise ValueError("host_key_missing_or_misbound")
    if config.get("configuration_change"):
        # Configuration is immutable for an active task. A requested mode/model
        # change is adopted only by a new host connection at a task boundary.
        assert_configuration_idle(config)
    if completion_factory is None:
        if not runtime_settings_report(config)["configured"]:
            raise ValueError("terminal_runtime_configuration_incomplete")
        from ..models.model_runtime import make_completion

        completion_factory = make_completion
    selector = TaskScopedFA(config, completion_factory)
    service = TerminalQueryService(config["journal_dir"], config["namespace"], JournalOnlyBackend(), query_backend=selector)
    selector.service = service
    return service


def dispatch(service: TerminalQueryService, action: str, payload: dict | str, caller: dict, *, actions: Mapping[str, HostAction] = QUERY_ACTIONS) -> dict:
    """Host-bound public calls; an action name can never enable owner APIs."""
    require_action(action, query_only=True, actions=actions)
    definition = actions[action]
    args = require_bound_session(caller, strict_json(payload) if isinstance(payload, str) else payload)
    session = service.session_binding(caller["session"])
    require_bound_session(caller, args, session)
    expired = getattr(service.query_backend, "read_only_expired", False)
    if expired and action not in {"status", "query_status_v2", "query_task_status_v2", "query_receipt_v2"}:
        raise PermissionError("memory_not_ready:expired:no_current_admitted_materials")
    try:
        result = definition.invoke(service, args)
    except ValueError as exc:
        receipt = getattr(exc, "receipt", None)
        availability = receipt.get("availability") if isinstance(receipt, dict) else None
        if (
            action != "query_v2"
            or not isinstance(receipt, dict)
            or not isinstance(availability, dict)
            or availability.get("status") != "unavailable"
            or availability.get("reason") != "context_expired"
            or receipt.get("state") != "failed"
            or receipt.get("reason") != "query_context_changed_during_selection"
        ):
            raise
        # Only a matching durable failed operation may produce this response.
        # It is not a query delivery and carries no usable/stale material.
        query_id = service.failed_query_id_for_receipt(args["session_id"], args["task_key"], args["request_id"], receipt)
        if query_id is None:
            raise
        return {
            "schema": "era-query-unavailable-v1",
            "status": "unavailable",
            "query_id": query_id,
            "request_id": args["request_id"],
            "availability": dict(availability),
            "receipt": receipt,
            "materials": [],
            "material_manifest": [],
            "automatic_retry": False,
            "authorizes_action": False,
            "response_available": False,
        }
    if not isinstance(result, dict):
        raise ValueError("invalid_host_response")
    if action == "query_v2":
        if not isinstance(result.get("query_id"), str) or not result["query_id"]:
            raise ValueError("invalid_host_response")
        # The library retains exact responses for owner audit/idempotency. The
        # terminal worker must not receive such a replay as stale instructions.
        # A lost acknowledgement still replays without a model call if fresh.
        service.validate_current_response(args["session_id"], args["task_key"], result["query_id"])
    if action == "status":
        config = getattr(service.query_backend, "config", {})
        result = {**result, "live_revocations": bool(config.get("memory_pointer_path"))}
    if expired:
        return {**result, "memory_state": "expired", "reason_memory_unavailable": "no_current_admitted_materials"}
    return result
