"""Registered environments and their versioned harnesses.

An evolved harness can use tools admitted by its current harness. A candidate
is retained only after the environment's regression checks."""

from __future__ import annotations

import json
from ..storage.pg import Row

from ..foundation import config
from ..storage import database as db
from ..models import llm

RESOLVE_ENV_SYSTEM = """[ВЫБОР СРЕДЫ] You are Era's Foundation Agent. Choose an execution environment
for the task from the available options:
{envs}
Return JSON only: {{"env":"name","confidence":0..1}}"""


def get(name: str) -> dict | None:
    """Read the active environment with this name and its declared tools."""
    r = db.envs_records().active_environment(name)
    if not r:
        return None
    e = dict(r)
    e["axes"] = json.loads(e["axes"])
    e["read_roots"] = json.loads(e["read_roots"])
    return e


def list_active() -> list[dict]:
    """Return the active environment definitions."""
    return [x for x in (get(r["name"]) for r in db.envs_records().active_environment_names()) if x]


def _harness_view(row: Row | None) -> dict | None:
    if row is None:
        return None
    harness = dict(row)
    for field in ("tools", "limits", "interventions"):
        harness[field] = json.loads(harness[field])
    return harness


def harness_active(env: str) -> dict | None:
    """Read the most recent active harness version for the named environment."""
    return _harness_view(db.envs_records().active_harness(env))


def resolve_env(task_text: str) -> str:
    """Select an active environment for the task text or fail when none is available."""
    envs = list_active()
    if not envs:
        raise ValueError("no_active_environment")
    listing = "\n".join(f"- {e['name']}: {e['title']}. {e['profile']}" for e in envs)
    out = llm.ask_role_json("fa", "fast", RESOLVE_ENV_SYSTEM.format(envs=listing), f"Task: {task_text}")
    name = str(out.get("env", "")).strip()
    if any(entry["name"] == name for entry in envs):
        return name
    if len(envs) == 1:
        return envs[0]["name"]
    raise ValueError("ambiguous_environment: choose one of " + ", ".join(sorted(entry["name"] for entry in envs)))


# Local harness evolution.

EVOLVE_SYSTEM = """[ЭВОЛЮЦИЯ ХАРНЕССА] You are Era's Foundation Agent. Review the environment
harness and recent worker successes and failures. Propose ONE mutation justified
by the observations. It may add, remove or revise an intervention, change
limits, or reorder or select tools from the environment's allowed set.
Return JSON only: {"tools":[...],"limits":{...},"interventions":[...],"rationale":"reason"}"""


def evolve_harness(env: str, operation_id: str = "") -> dict:
    """Run a harness revision operation for this environment and return its outcome."""
    from . import mutation_ops

    def abort(saved: dict) -> dict:
        cid = saved.get("candidate_id")
        if cid:
            row = db.envs_records().candidate_state(cid)
            if not row or row["env"] != env or row["parent_id"] != saved.get("previous_harness_id") or row["status"] != "кандидат":
                raise RuntimeError("harness abort candidate state inconsistent")
        return {"env": env, "accepted": None, "exam_complete": False, "candidate_id": cid}

    return mutation_ops.run("evolve_harness", {"env": env}, lambda oid: _evolve_harness(env, oid), abort, operation_id)


def _evolve_harness(env: str, operation_id: str = "") -> dict:
    """Mutate the active harness and promote the candidate only after its environment evaluation passes."""
    from . import polygon, operations, mutation_ops

    if operations.held_out():
        with db.atomic():
            return mutation_ops.finish(
                operation_id,
                {
                    "env": env,
                    "error": "frozen_profile",
                    "mutation_status": "not_started",
                    "evaluation_complete": False,
                    "exam_complete": False,
                    "accepted": None,
                    "deployed": False,
                },
            )
    e = get(env)
    h = harness_active(env)
    if not e or not h:
        raise ValueError(f"Environment or harness not found: {env}")
    c = db.envs_records()
    # Summarize recent outcomes in this environment.
    rows = c.recent_learning_outcomes(env)
    obs = "\n".join(f"- {r['outcome']}: {r['mismatch'] or 'no mismatch'}" for r in rows) or "(no observations)"
    out = llm.ask_role_json(
        "fa",
        "strong",
        EVOLVE_SYSTEM,
        f"Environment: {env} — {e['profile']}\n"
        f"Allowed tools: {h['tools']}\n"
        f"Current harness: tools={h['tools']}, "
        f"limits={h['limits']}, "
        f"interventions={h['interventions']}\n"
        f"Observations:\n{obs}",
        temperature=0.4,
        model=config.role_models().foundation,
    )
    allowed = set(h["tools"])
    requested_tools = out.get("tools", h["tools"])
    if not isinstance(requested_tools, list) or any(t not in allowed for t in requested_tools):
        raise ValueError("invalid_harness_tools")
    new_tools = list(dict.fromkeys(requested_tools))
    new_limits = {**h["limits"], **{k: v for k, v in (out.get("limits") or {}).items() if isinstance(v, (int, float))}}
    interventions = out.get("interventions", h["interventions"])
    if not isinstance(interventions, list) or not all(isinstance(x, str) and x.strip() for x in interventions):
        raise ValueError("interventions_must_be_a_list_of_strings")
    new_intervs = interventions[:8]
    cand_id = db.new_id("hrn")
    with db.atomic():
        c.insert_candidate(
            cand_id,
            env,
            h["version"] + 1,
            json.dumps(new_tools, ensure_ascii=False),
            json.dumps(new_limits, ensure_ascii=False),
            json.dumps(new_intervs, ensure_ascii=False),
            h["id"],
            db.now(),
        )
        if operation_id:
            operations.checkpoint(operation_id, "candidate", {"candidate_id": cand_id, "previous_harness_id": h["id"]})

    # Evaluate the same environment agent under both harnesses.
    def class_agents() -> dict[str, dict]:
        agents = c.active_agents(env)
        refs: dict[str, dict] = {}
        for agent in agents:
            refs.setdefault(agent["class_key"], dict(agent))
        return refs

    refs = class_agents()
    if not refs:
        with db.atomic():
            c.reject_candidate(cand_id)
            return mutation_ops.finish(
                operation_id,
                {
                    "env": env,
                    "candidate_id": cand_id,
                    "accepted": None,
                    "reason": "No active agent is available to evaluate this environment.",
                    "rationale": out.get("rationale", ""),
                    "mutation_status": "not_started",
                    "evaluation_complete": False,
                    "exam_complete": False,
                    "deployed": False,
                },
            )

    # Use only the working partition during harness evolution. The holdout remains reserved for comparing generations.
    def exercises() -> dict:
        return {cls: polygon.load_tasks(env=env, class_key=cls, holdout=False, native_only=True) for cls in refs}

    suites = exercises()
    if not all(suites.values()):
        with db.atomic():
            c.reject_candidate(cand_id)
            return mutation_ops.finish(
                operation_id,
                {
                    "env": env,
                    "candidate_id": cand_id,
                    "accepted": None,
                    "reason": "This environment has no evaluation tasks.",
                    "rationale": out.get("rationale", ""),
                    "mutation_status": "not_started",
                    "evaluation_complete": False,
                    "exam_complete": False,
                    "deployed": False,
                },
            )
    from . import settings
    from .exam_inputs import ExamInputs

    sources = ExamInputs()
    cand = harness_view(cand_id)
    exams = []
    for cls, agent in refs.items():
        tasks = suites[cls]
        exams.append(
            polygon.exam(
                lambda: sources.measure(lambda: polygon.run_for_agent(agent, tasks, harness=h), len(tasks)),
                lambda: sources.measure(lambda: polygon.run_for_agent(agent, tasks, harness=cand), len(tasks)),
                tol=settings.get("POLYGON_REGRESS_TOLERANCE"),
                runs=settings.get_int("POLYGON_RUNS"),
            )
        )
    accepted = all(result[0] and result[2] > 0 for result in exams)
    old_score = sum(result[1] for result in exams) / len(exams)
    new_score = sum(result[2] for result in exams) / len(exams)
    n_runs = sum(result[3] for result in exams)
    exam_details = [dict(row, class_key=cls) for cls, result in zip(refs, exams) for row in result[4]]
    gates = {row["class_key"]: row["quality_gate"] for row in exam_details if "quality_gate" in row}
    complete = gates.keys() == refs.keys()
    quality_gate: dict[str, object] = {
        key: complete and all(gate[key] for gate in gates.values())
        for key in ("paired_majority", "aggregate_non_regression", "task_evidence_valid", "per_task_non_regression", "passed")
    }
    quality_gate.update(
        criterion=polygon.EXAM_CRITERION,
        regressed_task_ids=sorted({tid for g in gates.values() for tid in g["regressed_task_ids"]}),
        per_task_means={tid: pair for g in gates.values() for tid, pair in g["per_task_means"].items()},
        improvement_demonstrated=False,
        by_class=gates,
    )
    with db.atomic():
        if not sources.valid() or harness_active(env) != h or class_agents() != refs or exercises() != suites:
            accepted = False
            quality_gate.update(passed=False, inputs_verified=False)
        if accepted:
            c.deploy_candidate(new_score, cand_id)
            c.displace(h["id"])
            db.log("харнесс.эволюция", env, {"v": h["version"] + 1, "score": new_score, "old": old_score})
        else:
            c.reject_scored_candidate(new_score, cand_id)
            db.log("харнесс.мутация-отклонена", env, {"score": new_score, "old": old_score})
        return mutation_ops.finish(
            operation_id,
            {
                "env": env,
                "candidate_id": cand_id,
                "mutation_status": "evaluated",
                "evaluation_complete": True,
                "exam_complete": True,
                "deployed": bool(accepted),
                "accepted": accepted,
                "old_score": old_score,
                "new_score": new_score,
                "runs": n_runs,
                "exam_criterion": polygon.EXAM_CRITERION,
                "quality_gate": quality_gate,
                "exam_details": exam_details,
                "version": h["version"] + 1,
                "rationale": out.get("rationale", ""),
                "changes": {"tools": new_tools, "limits": new_limits, "interventions": new_intervs},
            },
        )


def harness_view(harness_id: str) -> dict | None:
    """Read a harness version by ID, including its recorded configuration."""
    return _harness_view(db.envs_records().harness(harness_id))
