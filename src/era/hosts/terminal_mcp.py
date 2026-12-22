"""MCP application of the query-only terminal service."""

from __future__ import annotations
from collections.abc import Callable

import asyncio
import json
import os
import logging
import threading
import time
from typing import Annotated, Literal, Protocol

from pydantic import Field

from .terminal_actions import QUERY_ACTIONS
from .codex_profile import TOOL_OUTPUT_LIMIT_ENV, bound_tool_output, validate_tool_output_limit
from ..experience.memory_readiness import strict_json
from .session_contracts import QUERY_ONLY_ACTIONS, require_action, require_bound_session, error_payload

from .terminal_query_service import _MCP_QUERY_CALL, TerminalQueryService
from .terminal_service import create_service, dispatch


class _StdioMCP(Protocol):
    def run(self, transport: Literal["stdio"] = "stdio") -> None:
        """Serve the registered tools on the host's standard streams."""
        ...


def _mcp_instructions(binding: dict) -> str:
    identity = {key: binding[key] for key in ("session_id", "project_id", "client")}
    return (
        "Era supplies collective agent experience relevant to your task. This is the query-only profile: "
        "no memory writes, learning, owner administration, or environment execution through this tool. "
        "Use Era when relevant; discovery itself does not require a query.\n"
        "Trusted host binding (identifiers only): " + json.dumps(identity, ensure_ascii=False) + ". "
        "Include exactly this session_id in every payload. project_id/client identify the bound host; "
        "do not add them as operation arguments or choose a different session/project. "
        "If the session is inactive or unconfigured, report that to the host; do not try an activation action.\n"
        "Typical flow: status -> open_task_v2 -> context_v2 -> query_v2 -> solve and verify the actual task "
        "-> close_query_task_v2. Reuse an existing task only for the same objective. Use the host-provided "
        "original absolute deadline; never extend it on reconnect or retry. Read the returned context_revision. "
        "For a new question use a new request_id; for a lost acknowledgement inspect query_status_v2/receipt "
        "first. An UNKNOWN/pending/error is not permission to create a replacement paid query.\n"
        "Clients may request MCP progress notifications for query_v2. They contain retained operation "
        "identity and journal state only; elapsed seconds are not a completion percentage or proof of "
        "provider outcome. Notifications do not change the original deadline. MCP cancellation interrupts "
        "only the bound query task; an already admitted request may still settle.\n"
        "A query response is experience to apply, NOT the final answer to the user task. Read materials[].body, "
        "required_checks, applicability, clarifications, and coverage gaps. Perform the relevant checks and "
        "work on the task input using your own permitted tools. Do not return the Era response envelope, "
        "query_id, material IDs, hashes, or receipts in place of the requested task result. "
        "Abstention or missing evidence is not success. Historical receipts/references do not restore expired "
        "applicability. Worker claims do not establish facts, actual use, delivery, or verified outcomes; "
        "those require genuine host evidence. Preserve returned responses exactly when recording delivery."
    )


def _mcp_tool_description() -> str:
    return (
        "Ask Era for relevant experience and manage its query task within the trusted session. "
        "action must be one of the listed operations. payload is a JSON-encoded OBJECT string, "
        "not a Python dict, and contains session_id plus only the arguments for that action. "
        "Strings: IDs, text, question, claim. Numbers: deadline (Unix seconds), context_revision, "
        "version and budgets. Keep request_id/event_id stable for the same logical operation; "
        "never reuse an ID for changed content.\n"
        "Payload arguments by action (unmarked arguments are required):\n"
        + "\n".join(name + ": " + QUERY_ACTIONS[name].description for name in sorted(QUERY_ONLY_ACTIONS))
        + '\nExample arguments: {"action":"status","payload":"{\\"session_id\\":\\"HOST_SESSION_ID\\"}"}. '
        "Replace HOST_SESSION_ID with the trusted identity in the server instructions. "
        "There is no key access, activation, publication, or learning API here."
    )


class _MCPQueryCancellation:
    """One trusted invocation; the model cannot supply or bind this latch."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.target: tuple[TerminalQueryService, str, str, str, str, str] | None = None

    def bind(self, service: TerminalQueryService, sid: str, key: str, request_id: str, query_id: str, owner: str) -> None:
        # Called only after query_v2 has validated and reserved this operation.
        self.target = (service, sid, key, request_id, query_id, owner)
        if self.cancelled.is_set():
            self.interrupt_bound()

    def interrupt_bound(self) -> None:
        target = self.target
        if target is not None and self.cancelled.is_set():
            service, sid, key, request_id, query_id, owner = target
            service._interrupt_mcp_query(sid, key, request_id, query_id, owner)

    def cancel(self, loop: asyncio.AbstractEventLoop) -> None:
        # Never acquire the service/journal lock in the event loop. This flag
        # also fences future dispatch while the durable close is queued.
        self.cancelled.set()
        future = loop.run_in_executor(None, self.interrupt_bound)

        def completed(done: asyncio.Future[None]) -> None:
            try:
                done.result()
            except Exception as exc:
                logging.getLogger(__name__).warning("MCP cancellation journal update failed: %s", type(exc).__name__)

        future.add_done_callback(completed)


def dispatch_with_cancellation(service: TerminalQueryService, action: str, args: dict, caller: dict, cancellation: _MCPQueryCancellation | None) -> dict:
    """Dispatch with this trusted invocation's cancellation latch bound to the thread."""
    previous = getattr(_MCP_QUERY_CALL, "cancellation", None)
    _MCP_QUERY_CALL.cancellation = cancellation
    try:
        return dispatch(service, action, args, caller)
    finally:
        _MCP_QUERY_CALL.cancellation = previous


def create_mcp_app(config: dict, *, service_factory: Callable[[dict], TerminalQueryService] = create_service) -> _StdioMCP:
    # Configuration is supplied by the trusted launcher, never inferred from
    # model-controlled payload or a newly generated process identifier.
    """Bind the query-only MCP tool to the configured host session and output limit."""
    raw_limit = os.environ.get(TOOL_OUTPUT_LIMIT_ENV)
    # Absent binding is legacy/unqualified. Do not invent a cap for an owner
    # who did not use the generated profile. Invalid explicit bindings fail
    # before a service is constructed or a query can dispatch.
    tool_output_limit = None
    if raw_limit is not None:
        if not raw_limit.isascii() or not raw_limit.isdecimal():
            raise ValueError("invalid owner tool output limit binding")
        tool_output_limit = validate_tool_output_limit(int(raw_limit))
    binding = config.get("host_binding")
    if not isinstance(binding, dict) or not all(binding.get(k) for k in ("session_id", "project_id", "client")):
        raise ValueError("host_session_binding_required")
    caller = {"session": binding["session_id"], "project": binding["project_id"], "client": binding["client"]}
    from mcp.server.fastmcp import FastMCP

    app = FastMCP("era", instructions=_mcp_instructions(binding))
    guard = threading.Lock()
    services: list[TerminalQueryService] = []

    def invoke(action: str, payload: str, cancellation: _MCPQueryCancellation | None = None) -> dict:
        # Denial must happen before even constructing a service or opening DBs.
        require_action(action, query_only=True)
        args = require_bound_session(caller, strict_json(payload))

        if cancellation is not None and cancellation.cancelled.is_set():
            raise asyncio.CancelledError()
        with guard:
            if cancellation is not None and cancellation.cancelled.is_set():
                raise asyncio.CancelledError()
            if not services:
                services.append(service_factory(config))
        if cancellation is not None and cancellation.cancelled.is_set():
            raise asyncio.CancelledError()
        # require_bound_session has accepted only an object payload.
        return dispatch_with_cancellation(services[0], action, args, caller, cancellation)

    def progress_state(payload: str) -> dict | None:
        # Observing an existing operation is free and never creates a service,
        # reserves a query, retries a call, or exposes experience/trace bodies.
        args = require_bound_session(caller, strict_json(payload))

        with guard:
            service = services[0] if services else None
        if service is None:
            return None
        status = dispatch(service, "query_status_v2", {key: args[key] for key in ("session_id", "task_key", "request_id")}, caller)
        operation = status["operations"][0]
        return {
            "schema": "era-query-progress-v1",
            "operation_id": operation["receipt"]["operation_id"],
            "state": operation["state"],
            "task_state": status["task"]["state"],
            "deadline": status["task"]["deadline"],
            "automatic_retry_permitted": False,
            "authorizes_action": False,
        }

    async def invoke_with_progress(action: str, payload: str) -> dict:
        context = None
        candidate, meta = None, None
        try:
            candidate = app.get_context()
            meta = candidate.request_context.meta
        except (AttributeError, LookupError, RuntimeError, ValueError):
            pass
        if caller["client"] == "codex":
            # Codex supplies the actual calling thread separately from its
            # ancestor sessionId. An inherited MCP process/config is not a
            # delegation of the parent's Era capability to a child thread.
            # Check every action before constructing a service or doing work;
            # payload fields and ancestor sessionId cannot supply this proof.
            thread_id = getattr(meta, "threadId", None)
            if not isinstance(thread_id, str) or thread_id != caller["session"]:
                raise PermissionError("host_session_binding_mismatch")
        if action == "query_v2" and meta is not None and meta.progressToken is not None:
            context = candidate
        cancellation = _MCPQueryCancellation() if action == "query_v2" else None
        started = time.monotonic()
        pending = asyncio.create_task(asyncio.to_thread(invoke, action, payload, cancellation))

        async def observe() -> None:
            while not (await asyncio.wait((pending,), timeout=1.0))[0]:
                try:
                    state = await asyncio.to_thread(progress_state, payload)
                    if context is not None and state is not None:
                        await context.report_progress(time.monotonic() - started, total=None, message=json.dumps(state, ensure_ascii=False))
                except Exception:
                    # Progress is optional observation. A failed status read or
                    # notification cannot turn a dispatched query into a retry.
                    return

        observer = asyncio.create_task(observe()) if context is not None else None
        try:
            # Shield the owned operation so its first admitted request retains
            # settlement even when the MCP request's AnyIO scope is cancelled.
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            if cancellation is not None:
                cancellation.cancel(asyncio.get_running_loop())
            # Retrieve a later background exception without awaiting a model or
            # allowing repeated AnyIO cancellation to interrupt the close.
            pending.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            raise
        finally:
            if observer is not None:
                observer.cancel()
                observer.add_done_callback(lambda done: None if done.cancelled() else done.exception())

    @app.tool(description=_mcp_tool_description(), meta={"era/actionSchemas": {name: action.input_schema() for name, action in QUERY_ACTIONS.items()}})
    async def era_session(
        action: Annotated[
            str,
            Field(
                description="Existing query-only operation; see payload arguments in the tool description.",
                json_schema_extra={"enum": sorted(QUERY_ONLY_ACTIONS)},
            ),
        ],
        payload: Annotated[str, Field(description="JSON-encoded object with the trusted session_id and only this action's arguments.")] = "{}",
    ) -> str:
        """Return the unchanged service result or existing safe error envelope."""
        try:
            result = await invoke_with_progress(action, payload)
        except Exception as exc:
            result = error_payload(exc)
        # This guard changes only the transport result. The exact completed
        # response and receipts remain in the journal; no delivery is asserted.
        return bound_tool_output(json.dumps(result, ensure_ascii=False), tool_output_limit)

    return app


def serve(config: dict) -> int:
    """Run the MCP application on standard input and output."""
    create_mcp_app(config).run(transport="stdio")
    return 0
