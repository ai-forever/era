"""Class-scoped FA assembly; the live task is executor input, not a passport."""

from __future__ import annotations

import json

SCHEMA = "era-task-class-assembly-v1"


def class_contract(task: dict, environment: dict, harness: dict) -> dict:
    """An allowlist prevents exemplar text/criteria/answers entering assembly.

    The class key is the reusable routing scope selected at task admission.
    Environment profile and harness are the existing authoritative capabilities;
    assembly does not invent a universal output directory or new permissions.
    """
    class_key, env = task["class_key"], task["env"]
    if not all(isinstance(value, str) and value.strip() for value in (class_key, env)):
        raise ValueError("Assembly requires a task class and environment")
    return {
        "schema": SCHEMA,
        "class_key": class_key,
        "environment": env,
        "mission": f"Solve current tasks in class {class_key} in environment {env}",
        "environment_profile": environment.get("profile", ""),
        "tools": harness.get("tools", []),
        "limits": harness.get("limits", {}),
        "interventions": harness.get("interventions", []),
        "task_binding": "Current task and completion criteria arrive only at execution",
        "result_binding": "Result destination and permitted effects follow the environment and current task",
    }


def assembly_input(contract: dict, artifacts: list) -> str:
    # Artifacts remain conditional evidence with provenance, never the mission.
    """Build the JSON input for assembly from the reusable contract and supplied artifacts."""
    candidates = [{key: artifact.get(key) for key in ("id", "version", "kind", "status", "title", "class_key")} for artifact in artifacts]
    return json.dumps(
        {
            "reusable_class_contract": contract,
            "conditional_experience_references": candidates,
            "instructions": "Compose a reusable class agent. References are conditional examples; "
            "do not turn their task-specific objects, identifiers or results into permanent obligations.",
        },
        ensure_ascii=False,
        sort_keys=True,
    )
