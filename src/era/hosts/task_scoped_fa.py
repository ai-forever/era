"""Query-selection backend that binds one model-selection call to its MCP task and dispatch journal."""

from __future__ import annotations
from collections.abc import Callable

import json
from pathlib import Path
import time
from typing import Protocol, Required, TypedDict, Unpack


from .autonomy import digest
from ..experience.memory_publication import current_memory, load_current_memory
from .query_fa import QueryFABackend
from ..foundation.query_limits import TERMINAL_MAX_TURNS
from .terminal_query_service import _MCP_QUERY_CALL, TerminalQueryService


class _Selection(TypedDict, total=False):
    question: Required[str]
    intent: dict | None
    facts: dict | None
    capabilities: dict[str, bool | None] | list[str] | tuple[str, ...] | None
    address: dict | None
    budget: int | dict | None


class _TextCompletion(Protocol):
    text: str


class _CompletionFactory(Protocol):
    def __call__(
        self,
        config: dict,
        *,
        operation_id: str,
        deadline: float,
        is_active: Callable[[], bool],
        admit_dispatch: Callable[[dict], object],
        finish_dispatch: Callable[[dict], object],
    ) -> Callable[[dict, str, float], str | dict | _TextCompletion]:
        """Create the completion callback for one task and its two dispatch journal hooks."""
        ...


class TaskScopedFA:
    """Fresh FA completion state per reserved operation, shared journal/budget."""

    external_selection = True

    def __init__(self, config: dict, completion_factory: _CompletionFactory) -> None:
        self.config = dict(config)
        self.read_only_expired = False
        try:
            self.path = Path(current_memory(config)["path"])
        except ValueError as exc:
            if str(exc) != "memory_not_ready:expired:no_current_admitted_materials":
                raise
            self.read_only_expired = True
            self.path = Path(config["memory_path"])
        self.namespace = config["namespace"]
        self.completion_factory = completion_factory
        self.service: TerminalQueryService | None = None

    def _load(self) -> tuple[dict, dict]:
        _, memory, admitted = load_current_memory(self.config)
        if memory.get("namespace") != self.namespace:
            raise ValueError("memory_namespace_mismatch")
        return memory, admitted

    def validate_response(self, response: dict) -> None:
        """Validate the response against the current published memory before delivery."""
        memory, admitted = self._load()
        if digest(memory) != response.get("catalog_sha256"):
            raise PermissionError("query_catalog_changed_requires_new_query")
        allowed = {(card["id"], card["version"]) for card in admitted["cards"]}
        if any((m["id"], m["version"]) not in allowed for m in response["material_manifest"]):
            raise PermissionError("query_catalog_material_expired_or_revoked")

    def select(self, *, selection_context: dict | None = None, **kwargs: Unpack[_Selection]) -> dict:
        """Select material in the model scope bound to this task and query request."""
        from ..foundation.operation_metrics import operation_scope

        if selection_context is None:
            raise PermissionError("query_operation_not_owned")
        with operation_scope(selection_context["operation_id"]):
            return self._select_scoped(selection_context=selection_context, **kwargs)

    def _select_scoped(self, *, selection_context: dict, **kwargs: Unpack[_Selection]) -> dict:
        context = dict(selection_context)
        service = self.service
        if service is None:
            raise RuntimeError("query_service_not_bound")
        starting_hash: str | None = None

        def load_for_selection() -> tuple[dict, dict]:
            nonlocal starting_hash
            loaded = self._load()
            if starting_hash is None:
                starting_hash = digest(loaded[0])
            return loaded

        sid, key = context["session_id"], context["task_key"]
        operation_id, deadline = context["operation_id"], context["deadline"]
        with service.lock:
            operation = service.db.execute(
                "SELECT request_id,body FROM query_operations_v2 WHERE query_id=? AND session_id=? AND task_key=? AND state='pending'", (operation_id, sid, key)
            ).fetchone()
            if operation is None:
                raise PermissionError("query_operation_not_owned")
            owner = json.loads(operation["body"])["owner_token"]
        cancellation = getattr(_MCP_QUERY_CALL, "cancellation", None)
        if cancellation is not None:
            cancellation.bind(service, sid, key, operation["request_id"], operation_id, owner)

        def is_active() -> bool:
            if cancellation is not None and cancellation.cancelled.is_set():
                return False
            with service.lock:
                try:
                    task = service._query_task(sid, key)
                    row = service.db.execute("SELECT state,body FROM query_operations_v2 WHERE query_id=?", (operation_id,)).fetchone()
                    return (
                        row is not None
                        and row["state"] == "pending"
                        and json.loads(row["body"]).get("owner_token") == owner
                        and time.time() < deadline <= task["deadline"]
                    )
                except (ValueError, PermissionError):
                    return False

        completion = self.completion_factory(
            self.config,
            operation_id=operation_id,
            deadline=deadline,
            is_active=is_active,
            admit_dispatch=lambda record: service._admit_terminal_dispatch(sid, key, operation_id, owner, record),
            finish_dispatch=lambda record: service._finish_terminal_dispatch(sid, key, operation_id, record),
        )

        def checked_completion(request: dict, purpose: str, deadline: float) -> str | dict | _TextCompletion:
            # Cooperative cancellation concerns future dispatches. An already
            # sent call retains its receipt/uncertainty in the runtime journal.
            try:
                if not is_active():
                    raise ValueError("query_task_not_running")
                if digest(self._load()[0]) != starting_hash:
                    raise ValueError("query_catalog_changed_requires_new_query")
            except (ValueError, OSError) as exc:
                # This check ran before the completion/transport was entered.
                # Preserve zero *new* calls without erasing earlier receipts.
                vars(exc).update(provider_attempts=0, provider_dispatches=0, known_provider_attempts=0, accounting_state="not_dispatched")
                raise
            return completion(request, purpose, min(deadline, context["deadline"]))

        backend = QueryFABackend(
            self.path,
            self.namespace,
            checked_completion,
            max_turns=TERMINAL_MAX_TURNS,
            fits_request=getattr(completion, "fits_request", None),
            catalog_loader=load_for_selection,
        )
        try:
            from ..models.http_model_session import http_model_session
            from ..models.codex_model_session import codex_model_session

            with http_model_session(), codex_model_session():
                return backend.select(selection_context=context, **kwargs)
        finally:
            # Close before QueryService records this operation's failure. A late
            # executor callback must never interrupt a newer task request after
            # the bound operation has already become terminal.
            if cancellation is not None and cancellation.cancelled.is_set():
                cancellation.interrupt_bound()
