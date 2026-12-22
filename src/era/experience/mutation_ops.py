"""Synchronous mutation receipts; completed evidence reconciles, UNKNOWN never replays."""

from __future__ import annotations
from contextlib import ExitStack
from collections.abc import Callable
from collections.abc import Iterable
from era.foundation.callcontext import CallContext
import json

from ..storage import database as db
from ..models import llm
from . import operations
from ..foundation import runtime
from ..foundation.llm_errors import LLMAdmissionError, LLMBudgetError


def standalone_attempts_complete(attempt_ids: Iterable[str]) -> bool:
    """Exact durable execution evidence, independent from optional telemetry."""
    for attempt_id in attempt_ids:
        evidence = db.mutation_op_records().attempt_evidence(attempt_id)
        if len(evidence) != 1:
            return False
        row = evidence[0]
        if row["finished_at"] is None or row["status"] == "started" or row["detail"] is None:
            return False
        try:
            meta = json.loads(row["detail"])
        except (ValueError, TypeError):
            return False
        if not (meta.get("financial_enforcement") is False and meta.get("execution_status") in {"completed", "not_dispatched"}):
            return False
    return True


def require_scope_usage(call: CallContext | None = None) -> None:
    """Require durable terminal model execution for each operation attempt."""
    call = call or llm.current_scope()
    if call is None:
        return
    unresolved = call.snapshot()["unknown_execution_n"] or not standalone_attempts_complete(call.budget.attempts)
    if unresolved:
        raise LLMBudgetError("Model operation is unresolved; inspect before further work")


def model_work_blocked() -> bool:
    """Model work requires an owner scope with remaining time and resources."""
    call = llm.current_scope()
    if call is None:
        return True
    try:
        require_scope_usage(call)
    except LLMBudgetError:
        return True
    return call.remaining_s() <= 0 or call.budget.calls >= call.max_calls or call.budget.tokens >= call.max_tokens


def known_usage(operation_id: str, call: CallContext | None = None) -> dict:
    """Read persisted model usage for the operation and report its known execution state."""
    call = call or llm.current_scope()
    usage = operations.usage(operation_id, call.snapshot() if call else None)
    rows = db.mutation_op_records().operation_attempts(operation_id)
    if (
        (call is not None and call.snapshot()["unknown_execution_n"])
        or usage.get("unfinished_attempts")
        or not standalone_attempts_complete([row["id"] for row in rows])
    ):
        raise LLMBudgetError("Mutation execution is unresolved; inspect before further work")
    return {**usage, "execution_status": "completed", "financial_status": "not_reported" if usage.get("cost_usd") is None else "reported"}


def finish(operation_id: str, result: dict) -> dict:
    """Caller holds the transaction which applies publication effects."""
    if not operation_id:
        return result
    if not db.mutation_op_records().in_publication():
        raise RuntimeError("mutation completion requires an atomic publication")
    return operations.complete(operation_id, {**result, "usage": known_usage(operation_id)})


def run(kind: str, payload: dict, work: Callable[[str], dict], abort: Callable[[dict], dict], operation_id: str = "") -> dict:
    """Run the named mutation or reconcile its durable receipt on replay."""
    if not isinstance(operation_id, str) or len(operation_id) > 256:
        raise ValueError("invalid mutation operation_id")
    if not operation_id:
        return work("")
    outer = llm.current_scope()
    binding = {
        "arguments": payload,
        "project": runtime.caller()["project"],
        "phase": outer.phase if outer else "",
        "learning_allowed": not operations.held_out(),
    }
    with ExitStack() as lease:
        if kind == "propose_version":
            with db.atomic():
                # Serialize admission until peers can verify the exact input.
                # Retain only the session lease while judgments run.
                held = lease.enter_context(db.operation_records().proposal_guard(operation_id))
                oid, admitted, replay = operations.begin(kind, f"{kind}:{operation_id}", binding, operation_id, competing_proposal=not held)
        else:
            oid, admitted, replay = operations.begin(kind, f"{kind}:{operation_id}", binding, operation_id)
        if not admitted:
            if replay is None:
                raise RuntimeError("mutation_receipt_unavailable")
            return replay
        return _run_admitted(oid, work, abort)


def _run_admitted(oid: str, work: Callable[[str], dict], abort: Callable[[dict], dict]) -> dict:
    try:
        with llm.call_scope(operation_id=oid, execution_id=oid, phase="mutation") as call:
            try:
                return work(oid)
            except LLMAdmissionError as exc:
                # Only a typed local admission refusal proves no next dispatch.
                # All earlier usage must also be fully known. Ordinary deadlines,
                # response loss and commit failures remain UNKNOWN.
                usage = known_usage(oid, call)
                with db.atomic():
                    result = abort(operations.data(oid))
                    result.update(
                        mutation_status="aborted_budget",
                        evaluation_complete=False,
                        error="incomplete_mutation",
                        budget_reason=exc.error_type,
                        deployed=False,
                        usage=usage,
                    )
                    operations.checkpoint(oid, "aborted_budget", {"mutation_status": "aborted_budget", "usage": usage})
                    return operations.complete(oid, result)
    except Exception as exc:
        return operations.abort_uncommitted(oid, exc, mutation=True)


def quarantine_artifact(candidate_id: str | None) -> None:
    """A known abort may quarantine only an unjudged candidate it owns."""
    if not candidate_id:
        return
    from ..foundation import config

    with db.atomic():
        store = db.mutation_op_records()
        row = store.candidate_status(candidate_id)
        if not row or row["status"] != config.ST_NEW or store.has_verdict(candidate_id):
            raise RuntimeError("mutation abort candidate state inconsistent")
        store.quarantine(config.ST_QUARANTINE, candidate_id)
