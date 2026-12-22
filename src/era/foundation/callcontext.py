"""Shared task admission budget and attribution across nested LLM users."""

from __future__ import annotations
from collections.abc import Iterator

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import time
import threading
from functools import wraps

from . import config
from .llm_errors import LLMAdmissionError, LLMBudgetError, LLMConfigError
from collections.abc import Callable
from typing import Concatenate, ParamSpec, TypeVar

_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


def token_charge(reservation: int, prompt: int | None, completion: int | None, total: int | None = None, invalid: bool = False) -> tuple[int, int, bool]:
    """Return admission charge, known lower bound, and uncertainty for one physical attempt."""
    values = (prompt, completion, total)
    invalid = invalid or any(x is not None and (type(x) is not int or not 0 <= x <= 2147483647) for x in values)
    prompt, completion, total = (x if type(x) is int and 0 <= x <= 2147483647 else None for x in values)
    parts = (prompt or 0) + (completion or 0)
    full = prompt is not None and completion is not None
    conflict = total is not None and (parts > total or (full and total != parts))
    uncertain = invalid or conflict or (not full and total is None)
    known = max(total or 0, parts)
    return (max(reservation, known) if uncertain else known, known, uncertain)


@dataclass
class _Budget:
    calls: int = 0
    tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    unknown_tokens_n: int = 0
    known_cost_usd: float = 0.0
    unknown_cost_n: int = 0
    attempts: list[str] = field(default_factory=list)
    reservations: dict = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    accounting_broken: bool = False


def _locked(fn: Callable[Concatenate[CallContext, _Params], _Result]) -> Callable[Concatenate[CallContext, _Params], _Result]:
    @wraps(fn)
    def inner(self: CallContext, /, *args: _Params.args, **kwargs: _Params.kwargs) -> _Result:
        with self.budget.lock:
            return fn(self, *args, **kwargs)

    return inner


@dataclass
class CallContext:
    task_id: str = ""
    execution_id: str = ""
    operation_id: str = ""
    borrow_id: str = ""
    phase: str = ""
    request_id: str = ""
    max_calls: int = 64
    max_tokens: int = 200000
    max_cost_usd: float | None = None
    financial_enforcement: bool = False
    deadline: float = 0.0
    budget: _Budget = field(default_factory=_Budget)

    def __post_init__(self) -> None:
        if self.max_cost_usd is not None or self.financial_enforcement is not False:
            raise LLMConfigError("Monetary admission is unsupported; use call, token or time limits")

    def remaining_s(self) -> float:
        """Return the nonnegative seconds left before the monotonic deadline."""
        return max(0.0, self.deadline - time.monotonic())

    @_locked
    def admit(self, attempt_id: str, reservation: int) -> None:
        """Reserve token capacity and admit one attempt if the operation limits allow it."""
        if attempt_id in self.budget.reservations:
            raise LLMAdmissionError("Duplicate physical attempt ID", error_type="duplicate_attempt")
        if type(reservation) is not int or reservation < 1:
            raise LLMConfigError("Invalid token reservation")
        if self.remaining_s() <= 0:
            raise LLMAdmissionError("LLM scope deadline reached", error_type="deadline")
        if self.budget.calls >= self.max_calls:
            raise LLMAdmissionError("LLM scope call limit reached", error_type="call_limit")
        if self.budget.tokens + reservation > self.max_tokens:
            raise LLMAdmissionError("LLM scope token limit reached", error_type="token_limit")
        self.budget.reservations[attempt_id] = {"tokens": reservation, "status": "inflight"}
        self.budget.calls += 1
        self.budget.tokens += reservation
        self.budget.attempts.append(attempt_id)
        self.budget.unknown_cost_n += 1
        self.budget.unknown_tokens_n += 1

    @_locked
    def cancel_admission(self, attempt_id: str, reservation: int) -> None:
        """No dispatch happened because durable preflight logging failed."""
        row = self.budget.reservations.get(attempt_id)
        if not row or row["status"] != "inflight":
            return
        if type(reservation) is not int or reservation != row["tokens"]:
            raise LLMConfigError("Token reservation differs from admission")
        del self.budget.reservations[attempt_id]
        self.budget.calls -= 1
        self.budget.tokens -= reservation
        self.budget.attempts.remove(attempt_id)
        self.budget.unknown_cost_n -= 1
        self.budget.unknown_tokens_n -= 1

    @_locked
    def finish(
        self,
        reservation: int,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        cost_usd: float | None,
        *,
        attempt_id: str | None = None,
        execution_completed: bool | None = None,
        total_tokens: int | None = None,
        usage_invalid: bool = False,
    ) -> None:
        """Release the reservation and record the known usage and completion state."""
        if attempt_id is None:
            pending = [k for k, v in self.budget.reservations.items() if v["status"] == "inflight"]
            if len(pending) != 1:
                raise LLMConfigError("Settlement must identify the physical attempt")
            attempt_id = pending[0]
        row = self.budget.reservations.get(attempt_id)
        if not row:
            raise LLMConfigError("Settlement without admission")
        if type(reservation) is not int or reservation != row["tokens"]:
            raise LLMConfigError("Token reservation differs from admission")
        if execution_completed is not None and type(execution_completed) is not bool:
            raise LLMConfigError("Invalid execution confirmation")
        for value in (prompt_tokens, completion_tokens):
            if value is not None and (type(value) is not int or value < 0):
                raise LLMConfigError("Invalid token usage")
        if cost_usd is not None and (isinstance(cost_usd, bool) or not isinstance(cost_usd, (int, float)) or not 0 <= cost_usd < float("inf")):
            raise LLMConfigError("Invalid cost usage")
        receipt = (prompt_tokens, completion_tokens, cost_usd, total_tokens, usage_invalid)
        if row["status"] != "inflight":
            if row.get("receipt") != receipt or (row["status"] == "completed" and execution_completed is False):
                raise LLMBudgetError("Conflicting attempt settlement")
            if execution_completed is True:
                row["status"] = "completed"
            return
        row["status"] = "completed" if execution_completed is True else "unknown"
        row["receipt"] = receipt
        # Missing usage consumes the conservative reservation, never zero.
        if prompt_tokens is not None:
            self.budget.prompt_tokens += prompt_tokens
        if completion_tokens is not None:
            self.budget.completion_tokens += completion_tokens
        charge, _, uncertain = token_charge(reservation, prompt_tokens, completion_tokens, total_tokens, usage_invalid)
        self.budget.tokens += charge - reservation
        if not uncertain:
            self.budget.unknown_tokens_n -= 1
        if cost_usd is not None:
            self.budget.known_cost_usd += cost_usd
            self.budget.unknown_cost_n -= 1

    @_locked
    def snapshot(self) -> dict:
        """Return the operation limits, remaining capacity and usage recorded so far."""
        b = self.budget
        return {
            "task_id": self.task_id,
            "execution_id": self.execution_id,
            "operation_id": self.operation_id,
            "borrow_id": self.borrow_id,
            "phase": self.phase,
            "request_id": self.request_id,
            "calls": b.calls,
            "attempts": b.calls,
            "attempt_ids": list(b.attempts),
            "prompt_tokens": b.prompt_tokens,
            "completion_tokens": b.completion_tokens,
            "tokens": b.tokens,
            "token_budget_used": b.tokens,
            "unknown_tokens_n": b.unknown_tokens_n,
            "known_cost_usd": b.known_cost_usd,
            "unknown_cost_n": b.unknown_cost_n,
            "accounting_broken": b.accounting_broken,
            "financial_enforcement": self.financial_enforcement,
            "unknown_execution_n": sum(r["status"] in ("inflight", "unknown") for r in b.reservations.values()),
            "cost_usd": None if b.unknown_cost_n else b.known_cost_usd,
            "remaining_s": self.remaining_s(),
        }

    usage = snapshot


_CURRENT: ContextVar[CallContext | None] = ContextVar("era_llm_scope", default=None)


def current_scope() -> CallContext | None:
    """Return the call budget context bound to the current execution."""
    return _CURRENT.get()


@contextmanager
def call_scope(
    *,
    task_id: str = "",
    execution_id: str = "",
    operation_id: str = "",
    borrow_id: str = "",
    phase: str = "",
    request_id: str = "",
    max_calls: int | None = None,
    max_tokens: int | None = None,
    timeout_s: float | None = None,
    max_cost_usd: float | None = None,
    financial_enforcement: bool | None = None,
) -> Iterator[CallContext]:
    """Bind task and operation limits during this block and restore the previous context on exit."""
    parent = current_scope()
    calls = (parent.max_calls if parent else config.LLM_SCOPE_MAX_CALLS) if max_calls is None else max_calls
    tokens = (parent.max_tokens if parent else config.LLM_SCOPE_MAX_TOKENS) if max_tokens is None else max_tokens
    seconds = config.LLM_SCOPE_TIMEOUT_S if timeout_s is None else timeout_s
    if max_cost_usd is not None or (financial_enforcement is not None and financial_enforcement is not False):
        raise LLMConfigError("A call scope limits calls, tokens and elapsed time")
    if (
        type(calls) is not int
        or calls < 1
        or type(tokens) is not int
        or tokens < 1
        or isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or not 0 < seconds < float("inf")
    ):
        raise LLMConfigError("Invalid LLM scope limits")
    attrs = dict(task_id=task_id, execution_id=execution_id, operation_id=operation_id, borrow_id=borrow_id, phase=phase, request_id=request_id)
    if parent:
        attrs = {k: value or getattr(parent, k) for k, value in attrs.items()}
        if parent.phase:
            attrs["phase"] = parent.phase
        calls, tokens = min(calls, parent.max_calls), min(tokens, parent.max_tokens)
    deadline = time.monotonic() + seconds
    if parent:
        deadline = min(deadline, parent.deadline)
    ctx = CallContext(
        task_id=attrs["task_id"],
        execution_id=attrs["execution_id"],
        operation_id=attrs["operation_id"],
        borrow_id=attrs["borrow_id"],
        phase=attrs["phase"],
        request_id=attrs["request_id"],
        max_calls=calls,
        max_tokens=tokens,
        deadline=deadline,
        budget=parent.budget if parent else _Budget(),
    )
    token = _CURRENT.set(ctx)
    try:
        yield ctx
    finally:
        _CURRENT.reset(token)
