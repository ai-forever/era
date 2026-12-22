"""Generation of successor agents and their evaluation on the same tasks."""

from __future__ import annotations

import hashlib
import json
from ..storage.pg import PgConnection

from ..foundation import config, runtime
from ..storage import database as db
from ..storage.fa_records import FaRecords
from . import envs, weights, operations

from .fa_agents import _assemble_config, _birth, passport_view


def next_generation(agent_id: str, operation_id: str = "") -> dict:
    """Optional durable receipt; unknown mutations are never repeated."""
    if not isinstance(operation_id, str) or len(operation_id) > 256:
        raise ValueError("invalid generation operation_id")
    if not operation_id:
        return _next_generation(agent_id)
    from ..models import llm
    from ..foundation.llm_errors import LLMAdmissionError

    outer = llm.current_scope()
    binding = {
        "agent_id": agent_id,
        "project": runtime.caller()["project"],
        "phase": outer.phase if outer else "",
        "learning_allowed": not operations.held_out(),
    }
    oid, admitted, replay = operations.begin("next_generation", f"next_generation:{operation_id}", binding, operation_id)
    if not admitted:
        if replay is None:
            raise RuntimeError("generation_replay_missing")
        return replay
    try:
        with llm.call_scope(operation_id=oid, execution_id=oid, phase="mutation") as call:
            try:
                result = _next_generation(agent_id, _operation_id=oid)
            except LLMAdmissionError as exc:
                # Only the typed CallContext.admit refusal proves that the
                # next attempt never began. Late-response/unknown-usage errors
                # are not this type. Earlier work must also be fully known.
                from .mutation_ops import known_usage

                usage = known_usage(oid, call)
                saved = operations.data(oid)
                candidate_id = saved.get("candidate_id")
                with db.atomic():
                    store = db.fa_records()
                    if candidate_id:
                        candidate = store.candidate_parent(candidate_id)
                        if not candidate or candidate["parent_id"] != agent_id or candidate["status"] != "кандидат" or store.previously_examined(candidate_id):
                            raise RuntimeError("generation abort state inconsistent")
                    # A candidate stays quarantined, never an active/rejected
                    # quality outcome. No score or generations row is invented.
                    result = {
                        "agent_id": agent_id,
                        "passed": False,
                        "mutation_status": "aborted_budget",
                        "exam_complete": False,
                        "error": "incomplete_exam",
                        "budget_reason": exc.error_type,
                        "candidate_id": candidate_id,
                        "usage": usage,
                    }
                    operations.checkpoint(oid, "aborted_budget", {"mutation_status": "aborted_budget", "usage": usage})
                    return operations.complete(oid, result)
            if result.get("operation_state") == "completed":
                return result  # Generation effects and receipt already committed atomically.
            with db.atomic():
                return operations.complete(
                    oid,
                    {**result, "agent_id": agent_id, "mutation_status": "not_started", "exam_complete": False, "usage": operations.usage(oid, call.snapshot())},
                )
    except Exception as exc:
        # A late receipt/commit failure must not become committed activation
        # when a subsequent diagnostic write commits its connection.
        return operations.abort_uncommitted(oid, exc, mutation=True)


def _source_tasks(c: PgConnection | FaRecords, artifacts: list[dict[str, object]]) -> set[str]:
    """Follow persisted source links even if an intermediate card was retired."""
    store = c if isinstance(c, FaRecords) else FaRecords(c)
    tasks: set[str] = set()
    for card in artifacts:
        source = card.get("source_task_id")
        if source:
            if not isinstance(source, str):
                raise ValueError("invalid_generation_source_task")
            tasks.add(source)
        artifact_id = card["id"]
        if not isinstance(artifact_id, str):
            raise ValueError("invalid_generation_artifact_id")
        rows = store.source_tasks(artifact_id)
        tasks.update(r[0] for r in rows)
    return tasks


def _next_generation(agent_id: str, *, _operation_id: str = "") -> dict:
    """Rebuild from current memory and compare generations on the same held-out tasks. Break disagreement with another trial and enforce the per-task and overall regression constraints. An empty evaluation set cannot authorize release."""
    if operations.held_out():
        return {"passed": False, "error": "frozen_profile"}
    from . import polygon, settings

    store = db.fa_records()
    parent = store.agent(agent_id)
    if not parent:
        raise ValueError(f"Agent not found: {agent_id}")
    if parent["status"] != "активен":
        return {"passed": False, "reason": "inactive_generation_parent"}
    prev = dict(parent)
    t_row = store.task(json.loads(prev["config_json"]).get("task_id", ""))
    t = dict(t_row) if t_row else {"id": "", "text": prev["mission"], "done_criteria": "", "env": prev["env"], "class_key": prev["class_key"]}
    weights.recompute_all()
    exam_limit = settings.get_int("EXAM_TASK_LIMIT")

    def current_tasks() -> list[dict]:
        return polygon.load_tasks(class_key=prev["class_key"], env=prev["env"], holdout=True, native_only=True, limit=None)

    tasks = current_tasks()
    exam_set = "holdout"
    if not tasks:
        db.log("поколение.нет-экзамена", agent_id, {"класс": prev["class_key"], "причина": "полигон пуст: без экзамена не выпускаем"})
        return {
            "passed": False,
            "mode": "нет экзамена",
            "note": "No evaluation tasks are available. The candidate was not assembled. "
            "Add tasks with era_add_polygon_task or complete a task "
            "with a criterion. Verified successes are "
            "added to the evaluation set automatically.",
        }
    spec, arts, _ = _assemble_config(t)
    # Exclude tasks that produced the candidate's artifacts from its exam.
    slice_sources = _source_tasks(store, arts)
    leaked = [x for x in tasks if x.get("source_task_id") in slice_sources]
    tasks = [x for x in tasks if x.get("source_task_id") not in slice_sources][:exam_limit]
    if not tasks:
        db.log(
            "поколение.нет-экзамена",
            agent_id,
            {"класс": prev["class_key"], "причина": "после анти-утечки задач не осталось", "исключено": [x["id"] for x in leaked]},
        )
        return {
            "passed": False,
            "mode": "нет экзамена",
            "note": "Every evaluation task contributed experience to the candidate. "
            "An independent evaluation needs other tasks. "
            "Add independent tasks with era_add_polygon_task.",
        }
    with db.atomic():
        status = store.agent_status(agent_id)
        if status is None or status[0] != "активен":
            return {"passed": False, "reason": "inactive_generation_parent"}
        cand_id = _birth(spec, arts, t, generation=prev["generation"] + 1, parent_id=prev["id"], status="кандидат")
        if _operation_id:
            operations.checkpoint(
                _operation_id,
                "candidate_created",
                {
                    "candidate_id": cand_id,
                    "previous_agent_id": prev["id"],
                    "exam_context": {"task_ids": [x["id"] for x in tasks], "exam_set": exam_set, "leaked_excluded": len(leaked)},
                    "mutation_status": "exam_pending",
                },
            )
    h = envs.harness_active(prev["env"])
    cand = db.row_to_dict(store.agent(cand_id))
    if cand is None:
        raise RuntimeError("generation_candidate_missing")
    tol = settings.get("POLYGON_REGRESS_TOLERANCE")
    from .mutation_ops import model_work_blocked
    from .exam_inputs import ExamInputs

    sources = ExamInputs()

    # Reuse the previous generation's measured score only when the test set and harness both match.
    def exam_fingerprint(exercises: list[dict], harness: dict | None) -> str:
        return hashlib.sha256(
            json.dumps(
                {
                    "criterion": polygon.EXAM_CRITERION,
                    "tasks": exercises,
                    "harness": harness,
                    "environment": envs.get(prev["env"]),
                    "previous_agent_id": prev["id"],
                    "previous_config": prev["config_json"],
                    "previous_slice": polygon.agent_slice(prev),
                    "candidate_slice": polygon.agent_slice(cand),
                    "runs": settings.get_int("POLYGON_RUNS"),
                    "tolerance": settings.get("POLYGON_REGRESS_TOLERANCE"),
                    "external_inputs": config.exam_input_revision(),
                    "host_files": sources.files,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

    fp = exam_fingerprint(tasks, h)
    # A host can certify an immutable dataset revision. Without it files and
    # tools may have changed between exams even when the exercise text did not.
    revision = config.exam_input_revision() or ""
    cacheable = len(revision) == 64 and all(ch in "0123456789abcdef" for ch in revision)
    cache_row = store.cached_exam(f"examcache_{prev['id']}") if cacheable else None
    cached_pairs: list[tuple[float, list]] = []
    if cache_row:
        try:
            entry = json.loads(cache_row["value"])
            pairs = entry.get("pairs")
            if (
                entry.get("fp") == fp
                and isinstance(pairs, list)
                and all(isinstance(pair, list) and len(pair) == 2 and polygon.task_scores(pair[0], pair[1]) is not None for pair in pairs)
            ):
                cached_pairs = [(score, results) for score, results in pairs]
        except (ValueError, TypeError, AttributeError):
            pass
    measured: list[tuple[float, list]] = []

    def run_prev() -> tuple[float, list]:
        idx = len(measured)
        pair = cached_pairs[idx] if idx < len(cached_pairs) else sources.measure(lambda: polygon.run_for_agent(prev, tasks, harness=h), len(tasks))
        measured.append(pair)
        return pair

    passed, prev_score, new_score, n_runs, trials = polygon.exam(
        run_prev,
        lambda: sources.measure(lambda: polygon.run_for_agent(cand, tasks, harness=h), len(tasks)),
        tol,
        runs=settings.get_int("POLYGON_RUNS"),
        stop_check=model_work_blocked,
    )
    aborted = any(isinstance(d, dict) and d.get("aborted") for d in trials)
    gate: dict = next((d["quality_gate"] for d in reversed(trials) if "quality_gate" in d), {})
    if cacheable and not aborted and gate.get("task_evidence_valid") and sources.valid():
        cache_value = json.dumps({"fp": fp, "pairs": measured})
        with db.atomic():
            store.save_exam(f"examcache_{prev['id']}", cache_value, cache_value)
    # Two zero scores give no evidence for releasing the candidate.
    no_signal = passed and new_score <= 0.0 and prev_score <= 0.0
    if no_signal:
        passed = False
    detail: dict[str, object] = {
        "exam_set": exam_set,
        "leaked_excluded": len(leaked),
        "exam_criterion": polygon.EXAM_CRITERION,
        "quality_gate": gate,
        "no_signal": no_signal,
        "prev_cached": bool(cached_pairs),
        "aborted": aborted,
        "runs": trials,
    }
    mode = f"полигон ({n_runs} прогона, набор: {exam_set}" + (", prev из кэша" if bool(cached_pairs) else "") + ")"
    gid = db.new_id("gen")
    # Final generation changes and its optional receipt are one transaction;
    # earlier paid calls/candidate checkpoint intentionally remain durable.
    with db.atomic():
        excluded = _source_tasks(store, arts)
        current = [x for x in current_tasks() if x.get("source_task_id") not in excluded][: settings.get_int("EXAM_TASK_LIMIT")]
        if passed and (not sources.valid() or exam_fingerprint(current, envs.harness_active(prev["env"])) != fp):
            passed = False
            detail["reason"] = "exam_inputs_changed"
            detail["quality_gate"] = {**gate, "passed": False, "inputs_verified": False}
        return _finish_generation(store, gid, cand_id, prev, new_score, prev_score, passed, detail, mode, aborted, no_signal, _operation_id)


def _finish_generation(
    store: FaRecords,
    gid: str,
    cand_id: str,
    prev: dict[str, object],
    new_score: float,
    prev_score: float,
    passed: bool,
    detail: dict[str, object],
    mode: str,
    aborted: bool,
    no_signal: bool,
    operation_id: str | None,
) -> dict[str, object]:
    parent_id, environment = prev["id"], prev["env"]
    if not isinstance(parent_id, str) or not isinstance(environment, str):
        raise ValueError("invalid_generation_parent")
    status = store.agent_status(parent_id)
    if status is None or status[0] != "активен":
        store.reject_agent(cand_id)
        result = {"passed": False, "candidate_id": cand_id, "reason": "inactive_generation_parent"}
        return operations.complete(operation_id, result) if operation_id else result
    if operation_id:
        from .mutation_ops import known_usage

        usage = known_usage(operation_id)
        if aborted:
            # The older no-ID result shape remains unchanged below. New
            # receipts distinguish an incomplete exam from a measured reject.
            operations.checkpoint(operation_id, "aborted_exam", {"mutation_status": "aborted_exam", "usage": usage})
            return operations.complete(
                operation_id,
                {
                    "agent_id": parent_id,
                    "passed": False,
                    "mutation_status": "aborted_exam",
                    "exam_complete": False,
                    "error": "incomplete_exam",
                    "budget_reason": "exam_budget",
                    "candidate_id": cand_id,
                    "usage": usage,
                },
            )
    store.record_generation(gid, cand_id, parent_id, environment, new_score, prev_score, int(passed), json.dumps(detail, ensure_ascii=False), db.now())
    if passed:
        store.activate_agent(cand_id)
        store.supersede_parent(parent_id)
        db.log("поколение.выпущено", cand_id, {"prev": parent_id, "score": new_score, "prev_score": prev_score, "режим": mode})
    else:
        store.reject_agent(cand_id)
        db.log(
            "поколение.отклонено",
            cand_id,
            {
                "prev": parent_id,
                "score": new_score,
                "prev_score": prev_score,
                "режим": mode,
                "причина": ("бюджет экзамена исчерпан" if aborted else "нулевой счёт обоих поколений: нет сигнала качества" if no_signal else "регресс"),
            },
        )
    cand = passport_view(cand_id)
    previous = passport_view(parent_id)
    result = {
        "passed": passed,
        "mode": mode,
        "verdict_id": gid,
        "new_agent": cand,
        "score": new_score,
        "prev_score": prev_score,
        "generation": cand["generation"] if cand else None,
        "previous_availability": previous["availability"] if previous else "unavailable",
        "note": (
            "Released. The previous generation has been retired."
            if passed
            else (
                "An operation limit ended the evaluation. The candidate was not released."
                if aborted
                else "Both generations scored zero. The candidate was rejected. Add more tractable evaluation tasks."
                if no_signal
                else "A regression was found. The candidate was rejected. See previous_availability for the retained generation."
            )
        ),
    }
    if detail.get("exam_criterion"):
        result["exam_criterion"] = detail["exam_criterion"]
        result["quality_gate"] = detail.get("quality_gate", {})
    if operation_id:
        result = operations.complete(operation_id, {**result, "agent_id": parent_id, "mutation_status": "evaluated", "exam_complete": True, "usage": usage})
    return result
