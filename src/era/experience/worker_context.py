"""Reconstruct shared context from the durable task and report, never from other votes."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager

from ..core.worker_report import context_id, lesson_limit
from ..foundation import runtime, worker_frame
from ..foundation.worker_frame import revision as revision
from ..foundation.autonomy_journal import cleaned


def _excerpt(raw: object, size: int, *, journal: bool = False) -> str:
    value = cleaned(str(cleaned(raw) if isinstance(raw, (dict, list)) else (raw or "")))
    value = re.sub(r"""(?i)(password|api[_-]?key|secret|access[_-]?token|authorization)["']?\s*[:=]\s*["']?[^,;\s"']+""", "[redacted]", value)
    return value if len(value) <= size or (lesson_limit() is None and not journal) else value[: size // 2] + " …[excerpt]… " + value[-size // 2 :]


def _anchor(task_id: str, agent_id: str, project: str, session: str) -> dict:
    # External worker = initiating client within this task/session. The
    # assigned FA passport is a separate binding, not the client identity.
    return {
        "context_id": context_id(project, session, task_id, agent_id),
        "task_id": task_id,
        "worker_id": context_id(project, session, task_id, "external"),
        "fa_agent_id": agent_id,
    }


def admission_scope(task_id: str, criterion: str | None, goal: str | None) -> AbstractContextManager[None]:
    """Keep the original external-worker anchor even before FA routing."""
    caller = runtime.caller()
    fields = _anchor(task_id, "", caller["project"], caller["session"])
    fields.update(criterion=_excerpt(criterion, 640), goal=_excerpt(goal, 240))
    return worker_frame.bind(fields)


def _scope(task: dict, session: dict) -> dict:
    envelope, situation = task.get("envelope") or {}, task.get("situation") or {}
    fields = _anchor(task["task_id"], task["agent_id"], session["project_id"], session["session_id"])
    # Do not copy raw user requests, credentials, tool arguments, votes or other agents' conversations into the panel.
    fields.update(
        criterion=_excerpt(envelope.get("done_criteria"), 640),
        goal=_excerpt(situation.get("goal") or envelope.get("class_hint"), 240),
        relation=_excerpt(situation.get("relation"), 160),
        constraints=_excerpt(situation.get("constraints"), 500),
        facts=_excerpt(situation.get("facts"), 640),
        borrow_id=task.get("borrow_id") or "",
        delivered=[(a.get("id"), a.get("version")) for a in ((task.get("slice") or {}).get("artifacts") or [])[: (32 if lesson_limit() is not None else None)]],
    )
    if "host_steps_v1" in task:
        from . import host_steps

        fields["host_steps"] = host_steps.for_review(task)
    return fields


def task_scope(session: dict, task: dict) -> AbstractContextManager[None]:
    """Derive a fresh revision at retrieval, refresh, grounding and publication."""
    return worker_frame.bind(_scope(task, session))


def _summary(journal: str) -> dict:
    try:
        rows = json.loads(journal)
    except (ValueError, TypeError, RecursionError):
        rows = None
    if not isinstance(rows, list):
        return {"claim_excerpt": _excerpt(journal, 600, journal=True)}
    # Keep an explicit index for earlier steps even after the rolling prompt window advances.
    events = []
    for i, row in enumerate(rows[: (100 if lesson_limit() is not None else None)]):
        if not isinstance(row, dict):
            continue
        label = row.get("tool") or row.get("kind") or "entry"
        events.append([i + 1, _excerpt(label, 36), "error" if row.get("error_type") or row.get("kind") == "action_error" else "reported"])
    return {"index": events, "count": len(rows), "truncated": lesson_limit() is not None and len(rows) > 100}


@contextmanager
def report_scope(task: dict, agent_id: str, journal: str, result: str, lessons: Sequence[str] = (), situation: dict | None = None) -> Iterator[None]:
    """Use only the issuing worker's task binding and durable, sanitized report inputs."""
    caller = runtime.caller()
    task_id = task.get("id") or task.get("task_id")
    if not task_id or task.get("agent_id") not in (None, "", agent_id):
        raise ValueError("worker_context_owner_mismatch")
    base = worker_frame.current()
    if base:
        if base["task_id"] != task_id or base["fa_agent_id"] != agent_id:
            raise ValueError("worker_context_owner_mismatch")
    else:
        base = _anchor(task_id, agent_id, task.get("project") or caller["project"], task.get("session") or caller["session"])
    situation = situation or {}
    # Resolve bounded quoted evidence directly against the durable journal.
    # Offsets never authorize a tool or turn a worker claim into a host observation.
    claims = {}
    for lesson in lessons:
        ref = re.search(r"\nEvidence journal\[(\d{1,8}):(\d{1,8})\] SHA256: ([0-9a-f]{64})\Z", lesson)
        if not ref:
            continue
        start, end = map(int, ref.groups()[:2])
        quote = journal[start:end] if 4 <= end - start <= 512 and end <= len(journal) else ""
        if quote and hashlib.sha256(quote.encode()).hexdigest() == ref[3]:
            claims[ref[3]] = _excerpt(quote, 512)
    base.update(
        goal=_excerpt(situation.get("goal") or base.get("goal") or task.get("class_key"), 240),
        relation=_excerpt(situation.get("relation") or base.get("relation"), 160),
        constraints=_excerpt(situation.get("constraints") or base.get("constraints"), 500),
        facts=_excerpt(situation.get("facts") or base.get("facts"), 640),
        criterion=base.get("criterion") or _excerpt(task.get("done_criteria"), 640),
        worker_claim=_excerpt(result, 480),
        worker_evidence_claims=claims,
        reported_journal=_summary(journal),
    )
    with worker_frame.bind(base):
        yield


def execution_scope(agent: dict, context: dict | None, criteria: str, trace: list, cards: list) -> AbstractContextManager[None]:
    """Scope each internal FA execution call independently, including the final turn."""
    caller = runtime.caller()
    context = context or {}
    from ..models import llm

    call = llm.current_scope()
    task_id = context.get("task_id") or getattr(call, "task_id", None)
    if not task_id:
        from contextlib import nullcontext

        return nullcontext()
    worker = context.get("agent_id") or agent.get("id") or ""
    base = _anchor(task_id, worker, caller["project"], caller["session"])
    base.update(
        criterion=_excerpt(criteria, 640),
        borrow_id=context.get("borrow_id", ""),
        delivered=[(a.get("id"), a.get("version")) for a in cards[: (32 if lesson_limit() is not None else None)]],
        reported_journal=_summary(json.dumps(trace, ensure_ascii=False, default=str)),
    )
    return worker_frame.bind(base)
