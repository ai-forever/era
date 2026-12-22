"""Agent birth, health, passports and sessions of the Foundation Agent."""

from __future__ import annotations

import hashlib
import json

from ..foundation import config, runtime
from ..storage import database as db
from ..storage.fa_records import FaRecords
from . import envs, memory


DEFAULT_ENV = "standalone-terminal"


ASSEMBLE_SYSTEM = """[СБОРКА] You assemble reusable worker configurations for Era's Foundation Agent.
Given the class contract, environment profile and selected experience, choose a
name, a system prompt and a model tier. The worker prompt must:
1. State the mission, situation class and environment.
2. Apply relevant issued experience and identify every applied artifact by ID.
3. Return 0–5 independent raw lessons from its own work after completion.
This is not a quota. Use an empty array for no new experience. Do not split
one lesson into paraphrases. The platform encoder assigns type and conditions.
4. Report success or failure and, on failure, where actual observations diverged
from the supplied experience.
5. Respect the environment profile and gates. The active environment and task
determine output locations, allowed operations and tools.
Choose the protocol tier "лёгкая" for short routine work with ample relevant
experience, "средняя" for ordinary work and "сильная" for multistep or novel classes.
The configuration is reused across the class. Describe its mission without binding
it to one object, app, assignment, answer, empty selection or current artifact IDs.
The worker receives the exact task and completion criteria at each invocation.
Use applicable supplied sources. They confer no extra permissions and cannot
replace a gate. Apply examples only when their conditions match. Do not turn
their names, goals or actions into permanent obligations. Assembly has no access
to the concrete task text. Return JSON only: {"name":"...","system_prompt":"...",
"model_tier":"лёгкая|средняя|сильная","notes":"reason for the tier"}"""


def birth_gate(class_key: str, env: str) -> dict:
    """Check inherited permissions, duplicate agents and the population cap before creating an agent. Record a denial reason."""
    from . import settings

    store = db.fa_records()
    # Count agents marked for rebuild as duplicates so a new first-generation agent cannot bypass a failed generation exam.
    active = store.active_class(class_key, env)
    dup = next(iter(active), None)
    if dup:
        why = f"An active agent already exists for this class: {dup['id']}" + (
            ". It awaits a rebuild through era_next_generation" if dup["needs_rebuild"] else ""
        )
        return {"passed": False, "reason": why}
    n_active = store.active_count()[0]
    limit = settings.get_int("POPULATION_LIMIT")
    if n_active >= limit:
        return {"passed": False, "reason": f"Active population limit {limit} reached ({n_active} active). Retire or revoke an agent to free capacity."}
    return {"passed": True, "reason": ""}


def _routing_candidates(store: FaRecords, class_key: str, env: str) -> tuple:
    """One ordinary health policy for new admissions and generation reroutes."""
    cand, weak = None, []
    for r in store.routable(class_key, env):
        # Observed outcomes outrank reputation; rebuilding agents never bypass
        # their flag, even when they have few observations.
        health = _agent_health(r["id"])
        if health["observing"] or health["success_rate"] >= 0.5:
            cand = dict(r)
            break
        weak.append(r["id"])
    stuck = [r["id"] for r in store.rebuilding(class_key, env)]
    return cand, weak, stuck


def _agent_health(agent_id: str) -> dict:
    """Observed outcomes remain raw; a small sample does not retire an agent.

    Explicit failure counts even without verification; unverified success and
    held-out work do not count. Existing needs_rebuild flags are never cleared
    by this observation policy.
    """
    from . import settings

    rows = db.fa_records().eligible_outcomes(agent_id)
    counted = [r for r in rows if r["outcome"] == "неудача" or r["verified"] is not None]
    ok = sum(1 for r in counted if r["outcome"] == "успех" and r["verified"])
    minimum = max(1, settings.get_int("ROUTING_MIN_OBSERVATIONS"))
    return {
        "policy": "minimum_learning_sample_v1",
        "sample_n": len(counted),
        "verified_success_n": ok,
        "minimum_observations": minimum,
        "success_rate": ok / len(counted) if counted else None,
        "threshold": 0.5,
        "observing": len(counted) < minimum,
    }


def _rebuild_context(agent_ids: list[str], env: str) -> dict:
    """Bind failed recovery cache to actual agents, configs and exam setup."""
    from . import settings

    store = db.fa_records()
    agents = []
    for aid in sorted(set(agent_ids)):
        row = store.generation_configuration(aid)
        if row:
            generation = store.latest_exam(aid)
            agents.append(
                {
                    "id": row["id"],
                    "generation": row["generation"],
                    "config_sha256": hashlib.sha256(row["config_json"].encode()).hexdigest(),
                    "last_exam_id": generation["id"] if generation else None,
                }
            )
    harness = envs.harness_active(env) or {}
    exam = {key: settings.get(key) for key in ("EXAM_TASK_LIMIT", "POLYGON_RUNS", "POLYGON_REGRESS_TOLERANCE")}
    catalog = [dict(r) for r in store.exam_tasks()]
    context = {
        "schema": 1,
        "env": env,
        "agents": agents,
        "polygon_sha256": hashlib.sha256(json.dumps(catalog, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        "harness_sha256": hashlib.sha256(json.dumps(harness, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        "exam_settings": exam,
    }
    return context


def _assemble_config(t: dict, *, selected_worker_model: str = "") -> tuple[dict, list, str]:
    from . import assembly

    e = envs.get(t.get("env", DEFAULT_ENV)) or {"profile": "", "name": ""}
    h = envs.harness_active(t.get("env", DEFAULT_ENV)) or {}
    contract = assembly.class_contract({**t, "env": t.get("env", DEFAULT_ENV)}, e, h)
    arts = memory.slice_for(t["class_key"], query=t["class_key"], agent_env=t.get("env", ""))
    slice_txt = (
        "\n".join(f"- [{a['id']} v{a['version']} {a['kind']}/{a['status']} weight={a['weight']:.2f}] {a['title']}" for a in arts) or "(no experience selected)"
    )
    from ..models import llm

    user = assembly.assembly_input(contract, arts)
    if selected_worker_model:
        user += "\nDeclared deployment worker model: " + selected_worker_model
    from . import mindset as mindset_mod

    out = llm.ask_role_json("fa", "strong", mindset_mod.as_prompt() + "\n\n" + ASSEMBLE_SYSTEM, user, temperature=0.3, model=config.role_models().foundation)
    tier = out.get("model_tier", "сильная")
    model = selected_worker_model or config.role_models().ladder.get(tier, config.role_models().strong)
    if not isinstance(out.get("system_prompt"), str) or not out["system_prompt"].strip():
        raise ValueError("empty_agent_system_prompt")
    spec = {
        "name": str(out.get("name", "агент"))[:60],
        "system_prompt": str(out.get("system_prompt", "")),
        "assembly_scope": contract,
        "model": model,
        "model_tier": tier,
        "model_rationale": str(out.get("notes", ""))[:300],
    }
    return spec, arts, slice_txt


def _birth(spec: dict, arts: list, t: dict, generation: int, parent_id: str | None, status: str = "активен") -> str:
    from . import assembly

    agent_id = db.new_id("agn")
    h = envs.harness_active(t.get("env", DEFAULT_ENV)) or {}
    scope = spec.get("assembly_scope") or assembly.class_contract({**t, "env": t.get("env", DEFAULT_ENV)}, envs.get(t.get("env", DEFAULT_ENV)) or {}, h)
    if scope.get("schema") != assembly.SCHEMA or scope.get("class_key") != t["class_key"] or scope.get("environment") != t.get("env", DEFAULT_ENV):
        raise ValueError("Passport assembly scope differs from admitted task class")
    conf = {
        "system_prompt": spec["system_prompt"],
        "slice_ids": [{"id": a["id"], "version": a["version"]} for a in arts],
        "tools": h.get("tools", list(config.EXECUTOR_TOOLS)),
        "model": spec.get("model", config.role_models().strong),
        "model_tier": spec.get("model_tier", ""),
        "model_rationale": spec.get("model_rationale", ""),
        "task_id": t.get("id", ""),
        "assembly_scope": scope,
    }
    with db.atomic():
        db.fa_records().add_agent(
            agent_id,
            spec["name"],
            t.get("env", DEFAULT_ENV),
            t["class_key"],
            scope["mission"][:300],
            generation,
            parent_id,
            config.USER_NAME,
            json.dumps(config.AGENT_CLEARANCES, ensure_ascii=False),
            json.dumps(conf, ensure_ascii=False),
            db.now(),
            status,
            spec.get("model", ""),
        )
        db.log(
            "агент.рождён",
            agent_id,
            {
                "класс": t["class_key"],
                "среда": t.get("env"),
                "поколение": generation,
                "заводчик": config.USER_NAME,
                "срез": len(arts),
                "модель": spec.get("model_tier", ""),
                "статус": status,
            },
        )
    return agent_id


def passport_view(agent_id: str) -> dict | None:
    """Read the agent passport by ID, including its current task configuration."""
    a = db.row_to_dict(db.fa_records().agent(agent_id))
    if not a:
        return None
    a["clearances"] = json.loads(a["clearances"])
    conf = json.loads(a["config_json"])
    a["slice_ids"] = conf.get("slice_ids", [])
    a["tools"] = conf.get("tools", [])
    a["system_prompt"] = conf.get("system_prompt", "")
    a["model_tier"] = conf.get("model_tier", "")
    a["model_rationale"] = conf.get("model_rationale", "")
    for key in ("practice_identity", "expert_source"):
        if key in conf:
            a[key] = conf[key]
    health = _agent_health(agent_id)
    available = a["status"] == "активен" and not a.get("needs_rebuild")
    if available and not health["observing"] and health["success_rate"] < 0.5:
        available = False
    a["routable"] = available
    a["routing_health"] = health
    a["availability"] = (
        "observing"
        if available and health["observing"]
        else "ready"
        if available
        else "unavailable_pending_generation"
        if a["status"] == "активен"
        else "unavailable"
    )
    a.pop("config_json", None)
    return a


def touch_session() -> None:
    """Insert or update terminal session metadata when the session is present."""
    who = runtime.caller()
    if not who.get("session"):
        return
    store = db.fa_records()
    with db.atomic():
        store.touch_session(who["session"], who["client"] or "unknown", who["project"], db.now(), db.now())
