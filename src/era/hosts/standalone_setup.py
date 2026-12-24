"""Creation of a new, empty standalone installation and the validators it shares with its session."""

from __future__ import annotations

import os
import sys
from typing import Literal
from pathlib import Path
import time

from ..foundation.runtime_io import external_path, write_json
from ..models.model_configuration import normalize_model_configuration


SCHEMA = "era-standalone-session-v1"


def _label(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or "\x00" in value:
        raise ValueError("invalid_" + name)
    return value


def _select(root: str | Path) -> None:
    """Select this owner's unqualified database once, independently of other hosts."""
    from ..foundation import config

    config.configure_process(os.environ, data_dir=external_path(root))


def resource_policy(output: int, *, max_calls: int | None = 64, max_tokens: int | Literal["auto"] | None = "auto", recall_advice: bool = False) -> dict:
    """Resolve owner limits once. None explicitly opts out of that quota."""
    from ..core.worker_report import MAX_LESSONS

    if type(recall_advice) is not bool:
        raise ValueError("invalid_recall_advice")
    if max_tokens == "auto":
        # Allow one encoder and three reviews per proposal, plus intake.
        max_tokens = max(200_000, (4 * MAX_LESSONS + 2) * output)
    values = {"max_calls": max_calls, "max_tokens": max_tokens}
    if any(v is not None and (type(v) is not int or v < 1) for v in values.values()):
        raise ValueError("standalone_resource_limits_required")
    return {**{k: sys.maxsize if v is None else v for k, v in values.items()}, "recall_advice": recall_advice}


def initialize(
    data_root: str | Path,
    namespace: str,
    model_config: dict,
    *,
    max_calls: int | None = 64,
    max_tokens: int | Literal["auto"] | None = "auto",
    recall_advice: bool = False,
    collect_experience: bool = True,
    unbounded_lessons: bool = False,
    memory_mode: str | None = None,
) -> dict:
    """Create a new installation with zero artifacts. Never import historical DBs."""
    from ..core.decision_policy import memory_mode as parse_mode

    selected_mode = parse_mode("bastion" if memory_mode is None else memory_mode)
    root = external_path(data_root)
    namespace = _label(namespace, "namespace")
    models = normalize_model_configuration(model_config)
    if type(collect_experience) is not bool or type(unbounded_lessons) is not bool:
        raise ValueError("invalid_experience_settings")
    limits = resource_policy(models["max_output_tokens"] or 0, max_calls=max_calls, max_tokens=max_tokens, recall_advice=recall_advice)
    if "worker" not in models["role_models"]:
        raise ValueError("standalone_worker_model_required")
    if root.exists():
        raise FileExistsError("standalone_root_already_exists")
    learning = root / "learning"
    from ..storage import pg

    pg.check_connection()
    # Refuse a selected different core before creating any installation files.
    _select(learning)
    root.mkdir(parents=True, exist_ok=False)
    learning.mkdir()
    for name in ("runtime", "journals", "temp"):
        (root / name).mkdir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(root / "temp")
    from ..storage import database as db
    from .owner_stage import mark_learning_root, source_hash

    try:
        if db.standalone_session_records().count_artifacts()[0] != 0:
            raise RuntimeError("new_memory_not_empty")
        # This is host integration metadata, not knowledge or a native-tool grant.
        with db.atomic():
            db.standalone_session_records().insert_environment(
                "standalone-terminal",
                "External terminal",
                "The worker runs in the external terminal. Its own host owns tools and permissions. Era does not execute or authorize those tools.",
                "{}",
                "[]",
                db.now(),
            )
            db.standalone_session_records().insert_harness(db.new_id("hrn"), "standalone-terminal", "[]", "{}", "[]", db.now())
        source = source_hash()
        mark_learning_root(learning, namespace=namespace, source_sha256=source)
        config = {
            "schema": SCHEMA,
            "data_root": str(root),
            "learning_root": str(learning),
            "runtime_root": str(root / "runtime"),
            "journal_root": str(root / "journals"),
            "namespace": namespace,
            "memory_mode": selected_mode,
            "source_sha256": source,
            "model_configuration": models,
            "collect_experience": collect_experience,
            "unbounded_lessons": unbounded_lessons,
            **limits,
            "max_encoding_recoveries": 1,
            "task_text_facts": True,
            "batch_fact_policy": "semantic",
            "task_fact_policy": "semantic",
            "created_at": time.time(),
        }
        target = root / "owner-session.json"
        write_json(target, config)
        return {
            "status": "initialized_empty",
            "memory_mode": selected_mode,
            "config": str(target),
            "namespace": namespace,
            "learning_root": str(learning),
            "artifacts": 0,
            "model_calls": 0,
        }
    finally:
        db.close()
