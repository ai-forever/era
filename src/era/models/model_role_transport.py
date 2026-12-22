"""Durable standalone model calls for owner-controlled Era roles.

Execution evidence and financial telemetry are separate: a completed response
with no price is usable, while a lost/interrupted response is never replayed.
"""

from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import math
from os import PathLike
import threading
import time
from typing import Literal
import uuid

from .model_configuration import normalize_model_configuration
from ..foundation import domain_settings
from .model_timings import safe_stage_timings
from .transport_common import complete_text, confirmed_metadata, context_token_bound, parse_usage
from ..foundation.runtime_io import external_path
from ..foundation.runtime_io import digest as _digest, write_json as _write, io_path as _io_path
from ..foundation.llm_errors import LLMConfigError, LLMTelemetryError, LLMBudgetError

# The role is assigned by the calling component for the duration of one operation.
ModelRole = Literal["fa", "worker", "judge", "verifier", "reviser", "condense"]
active_role: ContextVar[ModelRole | None] = ContextVar("era_model_role", default=None)


class _Call:
    def __init__(self, owner: "ModelRoleTransport", deadline: float) -> None:
        self.owner, self.deadline = owner, deadline
        self.dispatch_started = False
        self.execution_completed = False
        self.completed_response: dict | None = None

    def preflight(self, request: dict[str, object], *, purpose: str) -> str:
        self.owner.validate(request, purpose, self.deadline)
        return self.owner.request_role(request)

    def complete(self, request: dict[str, object], *, purpose: str) -> dict[str, object]:
        return self.owner.complete(request, purpose, self)


class ModelRoleTransport:
    standalone = True

    def __init__(self, config: dict[str, object], *, operation_id: str, deadline: float, is_active: Callable[[], bool]) -> None:
        if (
            not isinstance(operation_id, str)
            or not operation_id
            or type(deadline) not in (int, float)
            or not math.isfinite(deadline)
            or not callable(is_active)
        ):
            raise LLMConfigError("Invalid owner model binding")
        self.settings = normalize_model_configuration(config)
        self.domain_settings = domain_settings.current()
        self.roles = self.settings["role_models"]
        # Complete settings (allow_incomplete=False) always carry both limits.
        context, output = self.settings["context_tokens"], self.settings["max_output_tokens"]
        if context is None or output is None:
            raise LLMConfigError("Missing model token limits")
        self.context_tokens = context
        self.max_output_tokens = output
        self.operation_id, self.deadline, self.is_active = operation_id, deadline, is_active
        runtime_root = config.get("runtime_root")
        if not isinstance(runtime_root, (str, PathLike)):
            raise LLMConfigError("Invalid owner runtime root")
        root = external_path(runtime_root)
        self.evidence_dir = root / ("roles-" + _digest(operation_id))
        self._active(deadline)
        try:
            _io_path(self.evidence_dir).mkdir(mode=0o700, parents=True, exist_ok=False)
        except FileExistsError:
            raise LLMConfigError("Owner operation already exists; inspect without replay") from None
        self.execution_id = "roles/" + uuid.uuid4().hex
        self.lock = threading.RLock()
        self.records: list[dict] = []
        self._seen: set[str] = set()
        self._blocked = False
        _write(
            self.evidence_dir / "operation.json",
            {
                "operation_id": operation_id,
                "execution_id": self.execution_id,
                "deadline": deadline,
                "model_backend": self.settings["model_backend"],
                "role_models": self.roles,
                "automatic_retries": 0,
                "financial_enforcement": False,
            },
        )

    def for_deadline(self, deadline: float, *, operation_id: str) -> _Call:
        """Bind a model call to this operation and its shorter effective deadline."""
        if operation_id != self.operation_id:
            raise LLMConfigError("Owner model operation binding mismatch")
        if type(deadline) not in (int, float) or not math.isfinite(deadline):
            raise LLMConfigError("Invalid owner call deadline")
        return _Call(self, min(deadline, self.deadline))

    def _active(self, deadline: float) -> None:
        if time.time() >= deadline or self.is_active() is not True:
            raise LLMBudgetError("Owner model call expired or cancelled", error_type="deadline")

    def role_for(self) -> str:
        """Resolve the role bound by the calling component."""
        explicit_role = active_role.get()
        if explicit_role is None:
            raise LLMConfigError("Model call requires an explicit role")
        if explicit_role not in self.roles:
            raise LLMConfigError("Model role is not configured for this installation")
        return explicit_role

    def model_for(self, tier: str, explicit: str, system: str) -> str:
        """Choose the configured role model or validate the explicitly requested model."""
        role = self.role_for()
        if role == "fa" and explicit in {v["model"] for v in self.roles.values()}:
            return explicit
        return self.roles[role]["model"]

    def request_role(self, request: dict) -> str:
        """Resolve the request’s role using the explicit role and the requested model."""
        if active_role.get() is not None:
            role = self.role_for()
            if self.roles[role]["model"] == request["model"]:
                return role
        for key, choice in self.roles.items():
            if choice["model"] == request["model"]:
                return key
        raise LLMConfigError("Requested model is not configured for any role")

    @contextmanager
    def core_role_configuration(self, stage: str) -> Iterator[None]:
        """Bind core evidence and prompts to the same stage-specific model choices."""
        from ..foundation import config
        from .http_model_session import http_model_session
        from .codex_model_session import codex_model_session
        from ..foundation.operation_metrics import operation_scope

        if stage == "autonomy" and "worker" not in self.roles:
            raise LLMConfigError("Autonomous execution requires an explicit worker model")
        foundation_role = "fa" if stage == "autonomy" else ("condense" if stage == "condense" else "reviser")
        defaults = config.role_models()
        tiers = defaults.worker_tiers
        if "worker" in self.roles:
            tiers = tuple((name, self.roles["worker"]["model"]) for name, _ in tiers)
        models = config.RoleModels(
            strong=self.roles["fa"]["model"],
            fast=self.roles["fa"]["model"],
            foundation=self.roles[foundation_role]["model"],
            verifier=self.roles["verifier"]["model"],
            worker_tiers=tiers,
            judge_panel=tuple((name, self.roles["judge"]["model"]) for name, _ in defaults.judge_panel),
        )
        with (
            domain_settings.bind(self.domain_settings),
            config.bind_role_models(models),
            http_model_session(),
            codex_model_session(),
            operation_scope(self.operation_id),
        ):
            yield

    def validate(self, request: dict, purpose: str, deadline: float) -> None:
        """Validate the request against the configured role, operation purpose and deadline."""
        if self._blocked:
            raise LLMTelemetryError("Earlier owner call is unresolved; no automatic retry")
        self._active(deadline)
        if not isinstance(purpose, str) or not purpose or purpose in self._seen:
            raise LLMConfigError("Owner call identity is missing or already used")
        if (
            not isinstance(request, dict)
            or request.get("model") not in {v["model"] for v in self.roles.values()}
            or not isinstance(request.get("messages"), list)
            or not request["messages"]
            or type(request.get("max_tokens")) is not int
            or not 0 < request["max_tokens"] <= self.max_output_tokens
        ):
            raise LLMConfigError("Owner model request is outside configured limits")
        if context_token_bound(request) > self.context_tokens:
            raise LLMConfigError("Owner model input exceeds declared capacity; history is not truncated")

    def complete(self, request: dict, purpose: str, bound: _Call) -> dict:
        """Dispatch a bound role-model request and return the completed response."""
        from .model_transport import create_transport

        with self.lock:
            self.validate(request, purpose, bound.deadline)
            role = self.request_role(request)
            request = deepcopy(request)
            effort = self.roles[role].get("reasoning_effort", self.settings["provider_config"].get("reasoning_effort"))
            if effort is not None:
                request["reasoning_effort"] = effort
                self.validate(request, purpose, bound.deadline)
            self._seen.add(purpose)
            number = len(self.records) + 1
            physical = self.execution_id + f"/call/{number}"
            row = {
                "operation_id": self.operation_id,
                "physical_operation_id": physical,
                "request_id": _digest([physical, purpose]),
                "purpose": purpose,
                "request_sha256": _digest(request),
                "model": request["model"],
                "deadline": bound.deadline,
                "state": "prepared",
                "cost_usd": None,
                "financial_status": "not_reported",
                "automatic_retries": 0,
            }
            self.records.append(row)
            path = self.evidence_dir / f"{number:04d}.json"
            try:
                _write(self.evidence_dir / f"{number:04d}-request.json", request)
                self._active(bound.deadline)
                settings = deepcopy(self.settings)
                settings["provider_config"]["reasoning_effort"] = self.roles[role].get(
                    "reasoning_effort", settings["provider_config"].get("reasoning_effort", "medium")
                )
                backend = create_transport(dict(settings))
                row.update(state="dispatch_intent", role=role)
                _write(path, row)
                self._active(bound.deadline)
                bound.dispatch_started = True
                response = backend.complete(deepcopy(request), deadline=bound.deadline, is_active=self.is_active)
                if not isinstance(response, dict):
                    raise LLMTelemetryError("Owner model returned an invalid response")
                execution = confirmed_metadata(response, backend=self.settings["model_backend"], model=request["model"])
                if execution is None:
                    raise LLMTelemetryError("Owner model completion identity is not confirmed")
                if timings := safe_stage_timings(execution.get("stage_timings_s")):
                    row["stage_timings_s"] = timings
                if complete_text(response) is None:
                    raise LLMTelemetryError("Owner role requires a complete text response")
                # Persist received evidence before any publication can follow.
                _write(self.evidence_dir / f"{number:04d}-response.json", response)
                reported_usage = parse_usage(response.get("usage")) or {}
                price = reported_usage.get("cost")
                if "total_tokens" in reported_usage:
                    row["total_tokens"] = reported_usage["total_tokens"]
                if price is not None:
                    row.update(cost_usd=price, financial_status="reported")
                row.update(state="completed", finished_at=time.time())
                _write(path, row)
                bound.execution_completed, bound.completed_response = True, response
                from ..foundation.operation_metrics import observe

                tokens = row.get("total_tokens")
                counts = {"tokens": tokens} if type(tokens) is int else {}
                observe("model_accounting", 0.0, count=1, unknown=int(price is None), **counts)
                self._active(bound.deadline)
                return response
            except BaseException as exc:
                # A provider adapter can prove a local refusal before dispatch.
                # A missing answer after dispatch remains an execution UNKNOWN.
                if getattr(exc, "dispatch_started", None) is False:
                    bound.dispatch_started = False
                if timings := safe_stage_timings(getattr(exc, "evidence", {}).get("stage_timings_s")):
                    row["stage_timings_s"] = timings
                usage = getattr(exc, "evidence", {}).get("usage")
                if isinstance(usage, dict):
                    price = (parse_usage(usage) or {}).get("cost")
                    row.update(usage=deepcopy(usage), cost_usd=price, financial_status="reported" if price is not None else "not_reported")
                self._blocked = True
                if bound.execution_completed:
                    row.update(delivery_status="cancelled_or_expired")
                else:
                    row.update(state="unknown" if bound.dispatch_started else "not_dispatched", finished_at=time.time())
                try:
                    _write(path, row)
                    private_evidence = getattr(exc, "private_evidence", None)
                    if private_evidence is not None:
                        _write(
                            self.evidence_dir / f"{number:04d}-failure-private.json",
                            {"error_type": type(exc).__name__, "error_code": getattr(exc, "code", None), "private_evidence": private_evidence},
                        )
                except OSError:
                    row["journal_persistence_failed"] = True
                raise
