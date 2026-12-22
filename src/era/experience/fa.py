"""Foundation Agent. Select a registered environment and route or assemble an agent.

Evaluate successors on the same tasks before releasing a generation."""

from __future__ import annotations

from ..foundation import runtime
from ..storage import database as db
from . import envs, memory, operations

# Imported names are re-exported: they are this module's public surface.
from .fa_agents import (
    ASSEMBLE_SYSTEM as ASSEMBLE_SYSTEM,
    _assemble_config,
    _birth,
    _rebuild_context,
    _routing_candidates,
    birth_gate,
    passport_view,
    touch_session,
)
from .fa_generations import _source_tasks as _source_tasks, next_generation as next_generation

# Task intake and routing.


def submit_task(text: str, env: str = "", done_criteria: str = "", class_hint: str = "", operation_id: str = "") -> dict:
    """Optionally retain an admission receipt; unresolved FA work never repeats."""
    if not isinstance(operation_id, str) or len(operation_id) > 256:
        raise ValueError("invalid submit operation_id")
    if not operation_id:
        resolved_env, hint, inferred = _resolve_submission(text, env, class_hint)
        return _admit_submission(text, resolved_env, done_criteria, hint, inferred)
    from . import borrows
    from ..models import llm

    oid, admitted, replay = operations.begin(
        "submit",
        f"submit:{operation_id}",
        {
            "text": text,
            "env": env,
            "done_criteria": done_criteria,
            "class_hint": class_hint,
            "project": runtime.caller()["project"],
            "learning_allowed": not operations.held_out(),
        },
        operation_id,
    )
    if not admitted:
        if replay is None:
            raise RuntimeError("submission_replay_missing")
        return replay
    task_id = db.new_id("tsk")
    try:
        from . import worker_context

        with (
            llm.call_scope(task_id=task_id, operation_id=oid, execution_id=oid, phase="submit"),
            worker_context.admission_scope(task_id, done_criteria, class_hint),
        ):
            # FA network calls and their billed attempts must commit outside
            # the admission transaction and must not hold the writer lock.
            resolved_env, hint, inferred = _resolve_submission(text, env, class_hint)
            with db.atomic():
                borrows.expire_stale()
                result = _admit_submission(text, resolved_env, done_criteria, hint, inferred, task_id=task_id)
                result = operations.complete(oid, {**result, "usage": operations.usage(oid)})
        return result
    except Exception as exc:
        # Even a proven local transport failure does not authorize redoing the
        # whole submission. FA may have completed an earlier paid stage.
        # Roll back an uncommitted admission also if the stage's final commit
        # itself failed; never let a later diagnostic commit its task effects.
        return operations.abort_uncommitted(oid, exc)


def _resolve_submission(text: str, env: str, class_hint: str) -> tuple:
    if not env or env == "auto":
        env = envs.resolve_env(text)
    elif not envs.get(env):
        raise ValueError(f"Unknown environment: {env}. Available environments: {[e['name'] for e in envs.list_active()]}")
    hint = str(class_hint or "").strip()
    if len(hint) > 120:
        raise ValueError("class_hint_too_long")
    # FA classification can call an LLM and must not hold the database writer
    # lock while waiting.  A supplied class is resolved inside the atomic
    # section because its `is_new` observation belongs to task admission.
    inferred = None if hint else memory.resolve_class(text)
    return env, hint, inferred


def _admit_submission(text: str, env: str, done_criteria: str, hint: str, inferred: dict | None, *, task_id: str = "") -> dict:
    tid = task_id or db.new_id("tsk")
    who = runtime.caller()
    with db.atomic():
        store = db.fa_records()
        if hint:
            # External integrations can own a stable taxonomy. The hint
            # remains explicit; it is not presented as FA inference.
            res: dict = {
                "class_key": hint,
                "is_new": not bool(store.known_class(hint)),
                "confidence": 1.0,
                "topic": hint.split(".", 1)[0],
                "source": "explicit-hint",
            }
        else:
            if inferred is None:
                raise RuntimeError("task_class_inference_missing")
            res = inferred
        store.add_task(
            tid,
            text,
            env,
            done_criteria,
            res["class_key"],
            int(res["is_new"]),
            db.now(),
            who["client"],
            who["project"],
            who["session"],
            int(not operations.held_out()),
        )
        touch_session()
        db.log("задача.принята", tid, {"класс": res["class_key"], "новый_класс": res["is_new"], "источник_класса": res.get("source", "FA")})
        cand, weak, stuck = _routing_candidates(store, res["class_key"], env)
        if cand:
            store.route(cand["id"], tid)
            db.log("задача.маршрутизирована", tid, {"агент": cand["id"]})
            return {"task_id": tid, "env": env, "class": res, "decision": "маршрутизация", "agent": passport_view(cand["id"])}
        if weak or stuck:
            # A weak agent that cannot accept the task must rebuild through the generation process rather than blocking its class indefinitely.
            for wid in weak:
                store.request_rebuild(wid)
            all_weak = weak + [x for x in stuck if x not in weak]
            db.log("агент.ослаб", all_weak[0], {"класс": res["class_key"], "среда": env, "действие": "needs_rebuild, поколение вместо дедлока"})
            return {
                "task_id": tid,
                "env": env,
                "class": res,
                "decision": "пересборка поколения",
                "weak_agents": all_weak,
                "rebuild_context": _rebuild_context(all_weak, env),
                "availability": "unavailable_pending_generation",
                "next": f"era_next_generation({all_weak[0]}), then retry era_submit_task",
            }
        return {"task_id": tid, "env": env, "class": res, "decision": "собрать нового", "next": "era_assemble_agent"}


def assemble_agent(task_id: str) -> dict:
    """Assemble the task’s worker and return its passport and memory slice or the blocking decision."""
    store = db.fa_records()
    task = store.task(task_id)
    if task is None:
        raise ValueError(f"Task not found: {task_id}")
    t = dict(task)

    def check_assignment() -> dict | None:
        current = store.assignment(task_id)
        if current is None or (current["class_key"], current["env"]) != (t["class_key"], t["env"]):
            return {"born": False, "reason": "task_scope_changed"}
        if current["status"] == "закрыта":
            return {"born": False, "reason": "task_closed"}
        if current["agent_id"]:
            return {"born": False, "passport": passport_view(current["agent_id"])}
        gate = birth_gate(t["class_key"], t["env"])
        if gate["passed"]:
            return None
        candidate, _, _ = _routing_candidates(store, t["class_key"], t["env"])
        if candidate:
            store.route(candidate["id"], task_id)
            db.log("задача.маршрутизирована", task_id, {"агент": candidate["id"]})
            return {"born": False, "passport": passport_view(candidate["id"])}
        db.log("гейт-рождения.отказ", task_id, gate)
        return {"born": False, "gate": gate}

    with db.atomic():
        result = check_assignment()
        if result is not None:
            return result
    from . import worker_context

    with worker_context.admission_scope(task_id, dict(t).get("done_criteria"), t["class_key"]):
        spec, arts, slice_txt = _assemble_config(t)
    with db.atomic():
        result = check_assignment()
        if result is not None:
            return result
        agent_id = _birth(spec, arts, t, generation=1, parent_id=None)
        store.assign_new_agent(agent_id, task_id)
    return {"passport": passport_view(agent_id), "slice_preview": slice_txt, "system_prompt": spec["system_prompt"]}
