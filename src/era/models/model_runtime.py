"""Task-bound Era retrieval using a model adapter, without a money gateway.

Execution state and optional usage are independent. A complete, valid answer
does not become UNKNOWN just because a provider supplies no price or token
counts. Cancellation, durable identity and original deadlines still apply.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from copy import deepcopy
from dataclasses import dataclass
import math
from os import PathLike
import re
import threading
import time

import uuid

from .model_protocol import ModelTransport
from .model_configuration import DEFAULT_MAX_REQUEST_BYTES
from .model_timings import safe_stage_timings
from .transport_common import complete_text, confirmed_metadata, context_token_bound, parse_usage, single_choice
from ..foundation.operation_metrics import operation_scope, stage, observe
from ..foundation.runtime_io import canonical, digest, external_path, io_path, write_json


from ..foundation.failure_codes import CodedFailure
from ..foundation.query_limits import TERMINAL_MAX_TURNS


class ModelRuntimeError(CodedFailure):
    def __init__(self, code: str, *, evidence: dict[str, object] | None = None) -> None:
        self.code, self.evidence = code, deepcopy(evidence or {})
        defaults = {
            "provider_attempts": 0,
            "provider_dispatches": 0,
            "known_provider_attempts": 0,
            "provider_receipts": [],
            "response_available": False,
            "elapsed_s": 0.0,
            "cost_usd": None,
            "cost_status": "not_provided",
            "accounting_state": "not_dispatched",
            "execution_state": "not_dispatched",
        }
        for key, default in defaults.items():
            setattr(self, key, deepcopy(self.evidence.get(key, default)))
        super().__init__(code)


@dataclass
class Completion:
    text: str
    provider_attempts: int | None
    receipt: dict
    provider_receipts: list
    elapsed_s: float
    cost_usd: float | None = None
    cost_status: str = "not_provided"
    accounting_state: str = "execution_completed"
    execution_state: str = "completed"
    provider_dispatches: int = 1
    known_provider_attempts: int = 0


def _positive(value: object) -> bool:
    return (type(value) is int or type(value) is float) and math.isfinite(value) and value > 0


def _answer(response: object) -> str:
    if single_choice(response) is None:
        raise ModelRuntimeError("fa_invalid_response")
    text = complete_text(response)
    if text is None:
        raise ModelRuntimeError("fa_incomplete_response")
    return text


def _usage(response: dict[str, object]) -> dict[str, int | float | None]:
    """Malformed optional telemetry is ignored; never invented or used as admission."""
    usage = parse_usage(response.get("usage")) or {}
    cost = usage.pop("cost", None)
    return {**usage, "cost_usd": None if cost is None else float(cost)}


def _record_usage(record: dict, usage: dict[str, int | float | None]) -> None:
    record.update(usage=usage, cost_usd=usage["cost_usd"], cost_status="reported" if usage["cost_usd"] is not None else "not_provided")


class TaskCompletion:
    def __init__(
        self,
        config: dict[str, object],
        *,
        operation_id: str,
        deadline: float,
        is_active: Callable[[], bool],
        admit_dispatch: Callable[[dict[str, object]], object] | None = None,
        finish_dispatch: Callable[[dict[str, object]], object] | None = None,
        transport: ModelTransport | None = None,
    ) -> None:
        if (
            not isinstance(config, dict)
            or not isinstance(operation_id, str)
            or not operation_id
            or len(operation_id) > 512
            or not _positive(deadline)
            or not callable(is_active)
            or any(x is not None and not callable(x) for x in (admit_dispatch, finish_dispatch))
        ):
            raise ModelRuntimeError("fa_invalid_configuration")
        self.model = config.get("fa_model")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ModelRuntimeError("fa_model_required")
        self.backend = config.get("model_backend")
        from .model_registry import backend_names

        if self.backend not in backend_names():
            raise ModelRuntimeError("model_backend_required")
        roles = config.get("role_models", {})
        if not isinstance(roles, dict) or not isinstance(roles.get("fa", {}), dict):
            raise ModelRuntimeError("fa_invalid_configuration")
        self.effort = roles.get("fa", {}).get("reasoning_effort")
        verifier = roles.get("verifier")
        if verifier is not None and (not isinstance(verifier, dict) or not isinstance(verifier.get("model"), str) or not verifier["model"].strip()):
            raise ModelRuntimeError("invalid_verifier_model")
        self.verifier_model = verifier["model"] if verifier is not None else self.model
        self.verifier_effort = verifier.get("reasoning_effort") if verifier is not None else self.effort
        # Validated as positive integers immediately below.
        context = config.get("context_tokens")
        output = config.get("max_output_tokens")
        byte_limit = config.get("transport_bytes", DEFAULT_MAX_REQUEST_BYTES)
        if type(context) is not int or type(output) is not int or type(byte_limit) is not int or not 0 < output < context or byte_limit <= 0:
            raise ModelRuntimeError("fa_invalid_context_limits")
        self.context_tokens, self.max_output_tokens, self.transport_bytes = context, output, byte_limit
        self.temperature = config.get("temperature", 0)
        if (type(self.temperature) is not int and type(self.temperature) is not float) or not math.isfinite(self.temperature):
            raise ModelRuntimeError("fa_invalid_temperature")
        runtime_root = config.get("runtime_root")
        if not isinstance(runtime_root, (str, PathLike)):
            raise ModelRuntimeError("fa_runtime_must_be_external")
        try:
            root = external_path(runtime_root)
        except (KeyError, ValueError, OSError):
            raise ModelRuntimeError("fa_runtime_must_be_external") from None
        self.namespace = config.get("namespace", "default")
        if not isinstance(self.namespace, str):
            raise ModelRuntimeError("fa_invalid_configuration")
        self.evidence_dir = root / digest([self.namespace, operation_id])
        if transport is None:
            from .model_transport import create_transport

            transport = create_transport(config)
        if not callable(getattr(transport, "complete", None)):
            raise ModelRuntimeError("invalid_model_transport")
        self.transport = transport
        try:
            io_path(self.evidence_dir).mkdir(mode=0o700, parents=True, exist_ok=False)
        except FileExistsError:
            raise ModelRuntimeError("fa_operation_already_exists") from None
        self.operation_id, self.deadline, self.is_active = operation_id, deadline, is_active
        self.admit_dispatch, self.finish_dispatch = admit_dispatch, finish_dispatch
        self.execution_id = self.namespace + "/terminal-fa/" + uuid.uuid4().hex
        self.records: list[dict] = []
        self._seen: set[str] = set()
        self._blocked = False
        self.lock = threading.RLock()
        try:
            write_json(
                self.evidence_dir / "operation.json",
                {
                    "schema": "era-model-operation-v2",
                    "operation_id": operation_id,
                    "execution_id": self.execution_id,
                    "deadline": deadline,
                    "model": self.model,
                    "verifier_model": self.verifier_model,
                    "backend": self.backend,
                    "namespace": self.namespace,
                    "automatic_retries": 0,
                },
            )
        except OSError:
            if not io_path(self.evidence_dir / "operation.json").exists():
                io_path(self.evidence_dir).rmdir()
            raise

    def _active(self, deadline: float) -> None:
        if time.time() >= deadline:
            raise ModelRuntimeError("fa_deadline_exceeded")
        if self.is_active() is not True:
            raise ModelRuntimeError("fa_operation_cancelled")

    def __call__(self, request: dict[str, object], purpose: str, deadline: float) -> Completion:
        with operation_scope(self.operation_id), self.lock:
            return self._complete(request, purpose, deadline)

    def _payload(self, request: dict, purpose: str) -> dict:
        independent = purpose == "era_query_verifier"
        effort = self.verifier_effort if independent else self.effort
        payload = {
            "model": self.verifier_model if independent else self.model,
            "messages": [{"role": "system", "content": request["system"]}] + deepcopy(request["messages"]),
            "max_tokens": self.max_output_tokens,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
        }
        if effort is not None:
            payload["reasoning_effort"] = effort
        return payload

    def _fits(self, payload: dict) -> bool:
        return context_token_bound(payload) <= self.context_tokens and len(canonical(payload).encode()) <= self.transport_bytes

    def fits_request(self, request: dict, purpose: str) -> bool:
        """Check exact model, framing and output allowances without reserving or dispatching a call."""
        return self._fits(self._payload(request, purpose))

    def _complete(self, request: dict[str, object], purpose: str, deadline: float) -> Completion:
        started = time.perf_counter()
        if self._blocked:
            raise ModelRuntimeError("fa_operation_requires_review")
        if not _positive(deadline):
            raise ModelRuntimeError("fa_invalid_deadline")
        effective = min(deadline, self.deadline)
        self._active(effective)
        if not isinstance(request, dict):
            raise ModelRuntimeError("fa_invalid_request")
        turn, messages = request.get("turn"), request.get("messages")
        if (
            request.get("operation_id") != self.operation_id
            or type(turn) is not int
            or not 1 <= turn <= TERMINAL_MAX_TURNS
            or not isinstance(request.get("system"), str)
            or not isinstance(messages, list)
            or not messages
            or not isinstance(purpose, str)
            or not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,128}", purpose)
        ):
            raise ModelRuntimeError("fa_invalid_request")
        for message in messages:
            if (
                not isinstance(message, dict)
                or set(message) != {"role", "content"}
                or message["role"] not in {"user", "assistant"}
                or not isinstance(message["content"], str)
            ):
                raise ModelRuntimeError("fa_invalid_request")
        identity = digest([self.operation_id, turn])
        if identity in self._seen:
            raise ModelRuntimeError("fa_call_already_attempted")
        # Both readers share the operation budget, never their message history.
        payload = self._payload(request, purpose)
        model = payload["model"]
        if not self._fits(payload):
            raise ModelRuntimeError("fa_context_would_omit_history")
        self._seen.add(identity)
        number = len(self.records) + 1
        call_id = self.execution_id + "/call/" + str(number)
        record: dict = {
            "schema": "era-model-call-v2",
            "operation_id": call_id,
            "logical_operation_id": self.operation_id,
            "request_id": digest([call_id, purpose]),
            "request_sha256": digest(payload),
            "deadline": effective,
            "model": model,
            "backend": self.backend,
            "purpose": purpose,
            "provider_attempts": 0,
            "known_provider_attempts": 0,
            "provider_dispatches": 0,
            "provider_receipts": [],
            "cost_usd": None,
            "cost_status": "not_provided",
            "accounting_state": "not_dispatched",
            "execution_state": "prepared",
            "status": "prepared",
            "elapsed_s": 0.0,
            "dispatch_admitted": False,
        }
        self.records.append(record)
        path = self.evidence_dir / f"{number:04d}.json"
        finish_started = False
        entered_transport = False
        record["response_available"] = False
        try:
            # Store the prepared transition with its request in one durable
            # replacement. The numbered receipt takes precedence once an
            # intent or final state exists (including on older installations).
            write_json(self.evidence_dir / f"{number:04d}-request.json", {"request": payload, "purpose": purpose, "prepared": record})
            self._active(effective)
            if self.admit_dispatch is not None:
                record["dispatch_admitted"] = None
                self.admit_dispatch(deepcopy(record))
                record["dispatch_admitted"] = True
            self._active(effective)
            record.update(
                execution_state="dispatched", status="dispatched", provider_dispatches=1, provider_attempts=None, accounting_state="execution_pending"
            )
            # A process exit between writing intent and entering the transport cannot
            # establish a physical dispatch. The live record is finalized below.
            write_json(path, {**record, "status": "dispatch_intent", "provider_dispatches": None})
            entered_transport = True
            with stage("model_wait", count=1):
                response = self.transport.complete(payload, deadline=effective, is_active=self.is_active)
            if isinstance(response, dict):
                _record_usage(record, _usage(response))
            text = _answer(response)
            metadata = confirmed_metadata(response, backend=self.backend, model=model)
            if metadata is None:
                raise ModelRuntimeError("fa_model_completion_identity_mismatch")
            if timings := safe_stage_timings(metadata.get("stage_timings_s")):
                record["stage_timings_s"] = timings
            attempts = metadata.get("physical_attempts")
            if attempts is not None and (type(attempts) is not int or attempts < 1):
                raise ModelRuntimeError("invalid_model_attempt_count")
            usage = _usage(response)
            receipt = {"request_id": record["request_id"], "model": model, "backend": self.backend, "execution_state": "completed", "usage": usage}
            # Only safe identifiers and actual runtime settings enter the summary.
            for key in ("thread_id", "turn_id", "reasoning_effort"):
                if isinstance(metadata.get(key), str):
                    receipt[key] = metadata[key]
            record.update(
                execution_state="completed",
                status="complete",
                provider_attempts=attempts,
                known_provider_attempts=attempts or 0,
                accounting_state="execution_completed",
                elapsed_s=max(0.0, time.perf_counter() - started),
                provider_receipts=[receipt],
            )
            _record_usage(record, usage)
            tokens = usage.get("total_tokens")
            counters = {"tokens": tokens} if type(tokens) is int else {}
            observe("model_accounting", 0.0, count=1, unknown=int(record["cost_usd"] is None), **counters)
            write_json(self.evidence_dir / f"{number:04d}-response.json", response)
            record["response_available"] = True
            write_json(path, record)
            if self.finish_dispatch is not None:
                finish_started = True
                self.finish_dispatch(deepcopy(record))
            self._active(effective)  # Completed late work cannot deliver stale guidance.
            return Completion(
                text,
                attempts,
                deepcopy(receipt),
                [deepcopy(receipt)],
                record["elapsed_s"],
                record["cost_usd"],
                record["cost_status"],
                known_provider_attempts=attempts or 0,
            )
        except (Exception, asyncio.CancelledError) as exc:
            self._blocked = True
            if timings := safe_stage_timings(getattr(exc, "evidence", {}).get("stage_timings_s")):
                record["stage_timings_s"] = timings
            reported = getattr(exc, "evidence", {}).get("usage")
            if isinstance(reported, dict):
                _record_usage(record, _usage({"usage": reported}))
            if record["execution_state"] != "completed":
                # The adapter can prove that validation/login failed before a
                # model turn was sent. Admission intent alone is not inference.
                if not entered_transport or getattr(exc, "dispatch_started", None) is False:
                    record.update(provider_dispatches=0, provider_attempts=0, known_provider_attempts=0)
                dispatched = record["provider_dispatches"] != 0
                record.update(
                    execution_state="unknown" if dispatched else "not_dispatched",
                    accounting_state="execution_unknown" if dispatched else "not_dispatched",
                    status="failed",
                    elapsed_s=max(0.0, time.perf_counter() - started),
                )
                if dispatched:
                    record["provider_attempts"] = None
            code = exc.code if isinstance(exc, ModelRuntimeError) else "fa_model_request_failed"
            reported_code = getattr(exc, "code", None)
            if isinstance(reported_code, str) and re.fullmatch(r"[a-z_]{1,100}", reported_code):
                code = reported_code
            record["error_code"] = code
            try:
                write_json(path, record)
                if self.finish_dispatch is not None and record["dispatch_admitted"] is True and not finish_started:
                    self.finish_dispatch(deepcopy(record))
            except Exception:
                record["journal_persistence_failed"] = True
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ModelRuntimeError(code, evidence=record) from None


def make_completion(
    config: dict,
    *,
    operation_id: str,
    deadline: float,
    is_active: Callable[[], bool],
    admit_dispatch: Callable[[dict], object] | None = None,
    finish_dispatch: Callable[[dict], object] | None = None,
) -> TaskCompletion:
    """Construct a task-scoped completion with the owner’s deadline and cancellation probe."""
    return TaskCompletion(
        config, operation_id=operation_id, deadline=deadline, is_active=is_active, admit_dispatch=admit_dispatch, finish_dispatch=finish_dispatch
    )
