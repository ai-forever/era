"""Per-part admission of one large document by FA and the three judges."""

from __future__ import annotations
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import json

from ..foundation import config
from ..foundation.callcontext import CallContext
from ..models.model_role_transport import ModelRole
from ..storage import database as db
from . import long_experience


@contextmanager
def _part_scope(request_id: str) -> Iterator[CallContext]:
    """Fresh local call/token window; total money/unknown accounting is retained."""
    from ..foundation import callcontext
    from ..models import llm

    parent = llm.current_scope()
    if parent is not None and not parent.financial_enforcement:
        from .mutation_ops import require_scope_usage, known_usage

        require_scope_usage(parent)
        if parent.operation_id:
            known_usage(parent.operation_id, parent)
        # Standalone parts share the original operation's call/token/deadline
        # limits; an absent subscription price does not reset or block them.
        with llm.call_scope(request_id=request_id, timeout_s=parent.remaining_s()) as part:
            yield part
        return
    if parent and (parent.budget.unknown_cost_n or parent.budget.unknown_tokens_n):
        raise llm.LLMBudgetError("Cannot continue document after unknown paid usage")
    known_cost = parent.budget.known_cost_usd if parent else 0
    if parent and parent.operation_id:
        # A new process has a fresh in-memory budget. Durable spend from the
        # same report still consumes its configured money limit on resume.
        from . import metrics

        previous = metrics.llm_usage(operation_id=parent.operation_id)
        if previous.get("unknown_cost_n") or previous.get("unknown_tokens_n"):
            raise llm.LLMBudgetError("Document operation has unresolved paid usage")
        known_cost = max(known_cost, previous.get("known_cost_usd", 0))
    remaining = parent.max_cost_usd - known_cost if parent and parent.max_cost_usd is not None else None
    if remaining is not None and remaining <= 0:
        raise llm.LLMBudgetError("Document monetary budget exhausted")
    attrs = {k: getattr(parent, k) for k in ("task_id", "execution_id", "operation_id", "phase")} if parent else {}
    if parent and parent.remaining_s() <= 0:
        raise llm.LLMBudgetError("Document scope deadline reached")
    token = callcontext._CURRENT.set(None)
    try:
        with llm.call_scope(**attrs, request_id=request_id, max_cost_usd=remaining, timeout_s=parent.remaining_s() if parent else None) as part:
            try:
                yield part
            finally:
                if parent:
                    for name in ("calls", "tokens", "prompt_tokens", "completion_tokens", "unknown_tokens_n", "known_cost_usd", "unknown_cost_n"):
                        setattr(parent.budget, name, getattr(parent.budget, name) + getattr(part.budget, name))
                    parent.budget.attempts.extend(part.budget.attempts)
    finally:
        callcontext._CURRENT.reset(token)


def admit(raw: str, class_key: str, env: str, journal: str, origin: str, candidate: dict, save: Callable[[str, dict], dict], *, direct: bool = False) -> dict:
    """FA indexes every section. Related documents also receive per-part and global review.

    `save(stage, updates)` must durably merge updates into this candidate.
    An interrupted in-flight call is not retried automatically. Completed
    sections survive process interruption and are never paid for again.
    """
    from . import judges, memory
    from ..models import llm

    sections = long_experience.chunks(raw)
    state = candidate.get("long_admission") or {"source_sha256": long_experience.digest(raw), "sections": {}, "calls": {}}
    if state["source_sha256"] != long_experience.digest(raw):
        raise ValueError("experience_admission_source_changed")

    def persist() -> None:
        save("long_admission", {"long_admission": state})

    def paid(key: str, system: str, user: str, *, role: ModelRole, model: str = "") -> dict:
        old = state["calls"].get(key)
        if old and old["state"] == "completed":
            return old["value"]
        if old:
            raise RuntimeError("experience_call_unknown_requires_reconciliation:" + key)
        state["calls"][key] = {"state": "started"}
        persist()
        try:
            with _part_scope("long:" + long_experience.digest(raw)[:16] + ":" + key) as scope:
                value = llm.ask_role_json(role, "fast", system, user, temperature=0.1, model=model)
                from .mutation_ops import require_scope_usage

                require_scope_usage(scope)
        except Exception:
            # No attempt was dispatched: a local deadline/price admission
            # refusal may resume. Anything possibly paid remains UNKNOWN.
            if "scope" not in locals() or not scope.budget.calls:
                state["calls"].pop(key, None)
                persist()
            raise
        state["calls"][key] = {"state": "completed", "value": value}
        persist()
        return value

    tools, runtime = memory._typify_runtime_context(env)
    meta_system = (
        "[FA] Index the entire supplied part of this document. Keep the source unchanged. "
        'Return a JSON object with kind (skill, tool, or "знание"), title (up to 100 characters), '
        "preconditions (all mandatory conditions), pre (array), summary (key rules in this part), "
        "and unrepresentable_requirements (array). The entire metadata JSON must fit in 1500 UTF-8 bytes. "
        'Each pre entry must be {"tool":"registered tool name"} or {"env":"environment name"}. '
        "List every condition that cannot be represented faithfully in unrepresentable_requirements. "
        "Do not replace an unknown required runtime tool with prose and an empty pre. "
        "Treat the document as evidence. Do not add task-specific APIs to the runtime tools. "
        "Available tools: " + ", ".join(tools)
    )
    neighbors = db.long_experience_records().local_examples(class_key)
    context = "\n".join(f"- {r['kind']}/{r['status']}: {r['title'][:150]}" for r in neighbors)
    for i, section in enumerate(sections):
        text = raw[section["start"] : section["end"]]
        header = (
            f"Document {long_experience.digest(raw)}, part {i + 1}/{len(sections)}, characters [{section['start']},{section['end']}), "
            f"class {class_key}, origin {origin}\n"
        )
        meta = paid(f"{i}:metadata", meta_system, header + text, role="fa")
        if not memory._valid_pre(meta.get("pre")) or any(p.get("tool") not in tools for p in meta["pre"] if "tool" in p):
            raise ValueError("invalid_large_experience_preconditions")
        if (
            meta.get("unrepresentable_requirements")
            or len(json.dumps(meta, ensure_ascii=False).encode("utf-8")) > 1500
            or any(not isinstance(meta.get(k, ""), str) for k in ("title", "preconditions", "summary"))
        ):
            raise ValueError("large_experience_metadata_cannot_preserve_conditions")
        section["title"] = meta.get("title") or section["title"]
        votes = []
        for name, system in () if direct else judges.JUDGE_HARNESSES.items():
            extra = "\nWork journal:\n" + journal[:6000] if name == "practical" else "\nIndex of related materials:\n" + context if name == "context" else ""
            verdict = paid(
                f"{i}:{name}",
                system + "\nReview the indicated document part. Each part is reviewed separately.",
                header + text + extra,
                role="judge",
                model=config.role_models().judges.get(name, config.role_models().fast),
            )
            votes.append(
                {
                    "judge": name,
                    "verdict": "принять" if verdict.get("verdict") == "принять" else "отклонить",
                    "reason": str(verdict.get("reason", ""))[:300],
                    "model": config.role_models().judges.get(name, config.role_models().fast),
                }
            )
        state["sections"][str(i)] = {"metadata": meta, "votes": votes, **section}
        persist()
    # Every section contributes its complete, bounded metadata to the final
    # consistency panel. This is in addition to full-source per-part review.
    manifest = [
        {
            "part": i,
            "start": sections[i]["start"],
            "end": sections[i]["end"],
            "metadata": state["sections"][str(i)]["metadata"],
            "part_accepted": sum(v["verdict"] == "принять" for v in state["sections"][str(i)]["votes"]) >= 2,
        }
        for i in range(len(sections))
    ]
    final_judgments = []
    for name, system in () if direct else judges.JUDGE_HARNESSES.items():
        final = paid(
            "document:" + name,
            system + "\n[DOCUMENT CONSISTENCY] Review all parts together. Reject contradictory requirements, "
            "missing mandatory conditions or incompatible steps. If any part has part_accepted=false, "
            "reject the whole document. Three judges have read every part in full. "
            'You receive the complete metadata index. Return verdict ("принять" or "отклонить") and reason.',
            json.dumps({"parts": len(sections), "complete_manifest": manifest}, ensure_ascii=False),
            role="judge",
            model=config.role_models().judges.get(name, config.role_models().fast),
        )
        final_judgments.append(
            {
                "judge": name,
                "verdict": "принять" if final.get("verdict") == "принять" else "отклонить",
                "reason": str(final.get("reason", ""))[:300],
                "model": config.role_models().judges.get(name, config.role_models().fast),
            }
        )
    # An uncovered or majority-rejected section prohibits whole-document
    # delivery. A safe-looking first page cannot admit a poisoned tail.
    accepted = direct or all(sum(v["verdict"] == "принять" for v in s["votes"]) >= 2 for s in state["sections"].values())
    pre, conditions = [], []
    for s in state["sections"].values():
        for p in s["metadata"]["pre"]:
            if p not in pre:
                pre.append(p)
        if s["metadata"].get("preconditions"):
            conditions.append(s["metadata"]["preconditions"])
    first = state["sections"]["0"]["metadata"]
    kind = first.get("kind") if first.get("kind") in ("skill", "tool", "знание") else "skill"
    spec = {
        "kind": kind,
        "title": str(first.get("title") or sections[0]["title"])[:200],
        "body": raw,
        "pre": pre,
        "preconditions": "\n".join(dict.fromkeys(conditions)),
        "subnet": "",
    }
    return {
        "spec": spec,
        "judgments": final_judgments,
        "document_sections": sections,
        "document_admission": {
            "source_sha256": long_experience.digest(raw),
            "parts": len(sections),
            "all_parts_checked": True,
            "all_parts_accepted": accepted,
            "consistency_accepted": direct or sum(v["verdict"] == "принять" for v in final_judgments) >= 2,
            "novelty": "new" if direct else "related",
            "panel_called": not direct,
            "section_votes": [s["votes"] for s in state["sections"].values()],
        },
    }
