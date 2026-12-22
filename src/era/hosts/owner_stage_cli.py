"""Operator-only isolated process entrypoint: python -m era.hosts.owner_stage_cli.

Never registered with worker MCP. Runtime model calls need an explicitly reviewed
request and execution limits.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

from ..foundation.failure_codes import error_detail
from ..foundation.runtime_io import external_path
from ..foundation.runtime_io import digest as _digest
from .owner_evolution import OwnerEvolution, OwnerEvolutionError


from collections.abc import Sequence


def _standalone_settings(value: dict) -> dict:
    from ..models.model_configuration import normalize_model_configuration

    settings: dict[str, object] = dict(normalize_model_configuration(value))
    root = external_path(value["learning_root"])
    settings["runtime_root"] = str(external_path(value.get("runtime_root", root / "model-runtime")))
    return settings


def _inspect_request(path: str | Path) -> tuple[dict, dict]:
    from .owner_evolution import read_stage_status, STAGES
    from ..experience.memory_readiness import strict_json

    path = external_path(path)
    value = strict_json(path.read_text("utf-8-sig"))
    if (
        not isinstance(value, dict)
        or value.get("schema") != "era-owner-stage-cli-v1"
        or value.get("learning") is not True
        or value.get("frozen") is not False
        or value.get("stage") not in STAGES
    ):
        raise OwnerEvolutionError("explicit_owner_learning_request_required")
    scope = dict(value["scope"])
    if not value.get("model_backend"):
        raise OwnerEvolutionError("explicit_model_backend_required")
    scope["owner_execution_sha256"] = _digest({"model_settings": _standalone_settings(value)})
    expected = {
        "schema": "era-owner-stage-request-v1",
        "operation_id": value["operation_id"],
        "namespace": value["namespace"],
        "stage": value["stage"],
        "source_sha256": value["source_sha256"],
        "learning_root": str(external_path(value["learning_root"])),
        "scope": scope,
        "policy": dict(value["policy"]),
        "execution_mode": "existing_core_standalone",
    }
    result = read_stage_status(value["journal_root"], namespace=value["namespace"], operation_id=value["operation_id"], expected_request=expected)
    return value, result


def status_request(path: str | Path) -> dict:
    """Read an exact original owner request's journal without core or transport."""
    _, result = _inspect_request(path)
    return {
        **result,
        "inspection_read_only": True,
        "inspection_provider_calls": 0,
        "lineage_count": len(result.get("lineage", [])),
        "evidence_count": len(result.get("receipt_refs", [])),
    }


def cancel_request(path: str | Path) -> dict:
    """Signal the original owner. Its terminal receipt decides the final outcome."""
    value, result = _inspect_request(path)
    operation_id = value["operation_id"]
    if result.get("recorded_state") != "running" and not (result.get("reason") == "incomplete_local_record" and result.get("request_sha256")):
        return {"operation_id": operation_id, "state": result["state"], "cancellation_requested": False}
    marker = external_path(value["learning_root"]) / ("cancel-" + _digest(operation_id))
    try:
        with marker.open("xb"):
            pass
    except FileExistsError:
        pass
    return {"operation_id": operation_id, "state": "cancellation_requested", "cancellation_requested": True}


def _select_declared_root(root: str | Path, namespace: str) -> Path:
    """Check that the root declares a learning, unfrozen memory of this namespace and source, then select it read-only.

    Returns the declared database path, which only identifies the Postgres schema of the root.
    """
    from ..experience.memory_readiness import strict_json
    from ..foundation.runtime_io import io_path as _io_path

    root = external_path(root)
    declared = strict_json(_io_path(root / "owner-learning.json").read_text("utf-8"))
    if not isinstance(declared, dict) or not isinstance(declared.get("database"), str):
        raise OwnerEvolutionError("invalid_learning_root")
    database = external_path(declared["database"])
    if (
        declared.get("schema") != "era-owner-learning-root-v1"
        or declared.get("namespace") != namespace
        or declared.get("learning") is not True
        or declared.get("frozen") is not False
        or external_path(declared["learning_root"]) != root
        or database.parent != root
    ):
        raise OwnerEvolutionError("declared_learning_database_required")
    _select(root, read_only=True)
    from ..foundation import config
    from .owner_stage import source_hash

    if external_path(config.DB_PATH) != database or declared.get("source_sha256") != source_hash():
        raise OwnerEvolutionError("selected_learning_database_or_source_mismatch")
    return database


def export_memory(root: str | Path, namespace: str, artifact_ids: list[str], snapshot_id: str, output: str | Path) -> dict:
    """Export exact selected core versions; export never grants query admission."""
    from ..foundation.runtime_io import write_new_json as _write_new
    from ..core.card_contract import label

    root, output = external_path(root), external_path(output)
    label(namespace)
    label(snapshot_id)
    if not isinstance(artifact_ids, list) or not artifact_ids or len(artifact_ids) > 8192 or len(set(artifact_ids)) != len(artifact_ids):
        raise OwnerEvolutionError("explicit_unique_artifact_ids_required")
    for identity in artifact_ids:
        label(identity)
    if not output.is_relative_to(root) or output.exists() or not output.parent.is_dir():
        raise OwnerEvolutionError("new_export_path_inside_learning_root_required")
    database = _select_declared_root(root, namespace)
    cards = _read_export_cards(database, artifact_ids)
    _write_new(output, {"schema": "era-card-export-v1", "snapshot_id": snapshot_id, "cards": cards})
    import hashlib

    return {
        "state": "exported_not_admitted",
        "path": str(output),
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "count": len(cards),
        "namespace": namespace,
        "provider_calls": 0,
    }


def _read_export_cards(database: str | Path, artifact_ids: Sequence[str]) -> list[dict]:
    from ..storage import database as db
    from ..experience import memory

    with db.read_only_snapshot(database) as connection:
        frozen = connection.execute("SELECT value FROM meta WHERE key='snapshot_frozen'").fetchone()
        if frozen and frozen[0] == "1":
            raise OwnerEvolutionError("selected_database_is_frozen")
        cards = []
        for identity in artifact_ids:
            card = memory.artifact_view(identity)
            if card is None:
                raise OwnerEvolutionError("selected_artifact_missing")
            card = dict(card)
            if isinstance(card.get("pre_json"), str):
                card["pre_json"] = json.loads(card["pre_json"])
            cards.append(card)
        return cards


def queue_reviews(root: str | Path, namespace: str, *, stage: str = "lifecycle") -> dict:
    """Inspect an existing learning queue in one read-only transaction."""
    if stage not in {"lifecycle", "condense"}:
        raise OwnerEvolutionError("supported_owner_queue_stage_required")
    database = _select_declared_root(root, namespace)
    from ..storage import database as db
    from ..experience import lifecycle

    with db.read_only_snapshot(database) as connection:
        frozen = connection.execute("SELECT value FROM meta WHERE key='snapshot_frozen'").fetchone()
        if frozen and frozen[0] == "1":
            raise OwnerEvolutionError("selected_database_is_frozen")
        if stage == "condense":
            from ..experience import condense

            groups = condense.pending_groups()
            return {
                "state": "pending_groups",
                "namespace": namespace,
                "stage": stage,
                "groups": groups,
                "count": len(groups),
                "inspection_read_only": True,
                "inspection_provider_calls": 0,
            }
        reviews = lifecycle.pending_reviews()
    return {
        "state": "pending_reviews",
        "namespace": namespace,
        "reviews": reviews,
        "count": len(reviews),
        "inspection_read_only": True,
        "inspection_provider_calls": 0,
    }


def _select(root: str | Path, *, read_only: bool = False) -> Path:
    # Stage commands own a fresh core process and an explicitly selected root.
    if "era.foundation.config" in sys.modules:
        raise OwnerEvolutionError("owner_cli_requires_fresh_process")
    root = external_path(root)
    from ..foundation import config

    config.configure_process(os.environ, data_dir=root)
    temp = root / "temp"
    if not read_only:
        temp.mkdir(parents=True, exist_ok=True)
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(temp)
    return root


def init_root(root: str | Path, namespace: str) -> dict:
    """Create an empty external learning root for the named owner namespace."""
    if not isinstance(namespace, str) or not namespace or len(namespace) > 256:
        raise ValueError("namespace_required")
    root = external_path(root)
    root.mkdir(parents=True, exist_ok=False)
    _select(root)
    from ..storage import database as db
    from .owner_stage import mark_learning_root, source_hash

    try:
        code = source_hash()
        mark_learning_root(root, namespace=namespace, source_sha256=code)
        return {"state": "initialized_empty_learning_root", "learning_root": str(root), "namespace": namespace, "source_sha256": code, "provider_calls": 0}
    finally:
        db.close()


def run_request(path: str | Path) -> dict:
    """Validate the saved owner request and run its addressed lifecycle or consolidation stage."""
    path = external_path(path)
    from ..experience.memory_readiness import strict_json

    value = strict_json(path.read_text("utf-8-sig"))
    if not isinstance(value, dict):
        raise OwnerEvolutionError("invalid_stage_request")
    if value.get("schema") != "era-owner-stage-cli-v1" or value.get("learning") is not True or value.get("frozen") is not False:
        raise OwnerEvolutionError("explicit_owner_learning_request_required")
    if value.get("model_backend") is None:
        raise OwnerEvolutionError("explicit_model_backend_required")
    root = external_path(value["learning_root"])
    if not (root / "owner-learning.json").is_file():
        raise OwnerEvolutionError("new_declared_learning_root_required")
    scope = dict(value["scope"])
    settings = _standalone_settings(value)
    runtime_root = external_path(settings["runtime_root"])
    if not runtime_root.is_relative_to(root):
        raise OwnerEvolutionError("owner_runtime_outside_learning_root")
    scope["owner_execution_sha256"] = _digest({"model_settings": settings})
    journal = external_path(value["journal_root"])
    if journal == root or journal.is_relative_to(runtime_root):
        raise OwnerEvolutionError("separate_owner_journal_required")
    policy = value.get("policy")
    if not isinstance(policy, dict):
        raise OwnerEvolutionError("explicit_existing_stage_policy_required")
    if value["stage"] == "lifecycle":
        from ..experience.lifecycle import _policy

        _policy(policy)
    elif value["stage"] == "condense":
        from ..experience.condense_stage import STAGE_POLICY, _stage_policy

        if set(policy) != set(STAGE_POLICY):
            raise OwnerEvolutionError("complete_existing_condensation_policy_required")
        _stage_policy(policy)
    owner = OwnerEvolution(journal, learning_root=root, learning=True, frozen=False, namespace=value["namespace"], source_sha256=value["source_sha256"])

    class Run:
        execution_mode = "existing_core_standalone"
        last_usage: dict | None = None

        def __call__(self, request: dict) -> dict:
            _select(root)
            from ..storage import database as db
            from .owner_stage import ExistingStageRunner
            from ..models.model_role_transport import ModelRoleTransport

            deadline = request["scope"]["deadline_unix"]
            cancel = root / ("cancel-" + _digest(request["operation_id"]))
            runner = None
            try:
                transport = ModelRoleTransport(
                    settings, operation_id=request["operation_id"], deadline=deadline, is_active=lambda: not cancel.exists() and time.time() < deadline
                )
                runner = ExistingStageRunner(transport)
                return runner(request)
            finally:
                if runner is not None:
                    self.last_usage = runner.last_usage
                db.close()

    # Existing journal claims are inspected before importing/configuring core or
    # constructing a new transport. UNKNOWN and old deadlines never rerun.
    return owner.run(value["operation_id"], value["stage"], scope=scope, policy=dict(value["policy"]), runner=Run())


def main(argv: list[str] | None = None) -> int:
    """Dispatch the owner-stage command and return the exit code for its outcome."""
    parser = argparse.ArgumentParser(description="Owner-controlled Era learning stages; not a worker tool")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--data-root", required=True)
    init.add_argument("--namespace", required=True)
    run = sub.add_parser("run")
    run.add_argument("--request", required=True)
    background = sub.add_parser("start-background", help="Submit one reviewed condensation request and return after its durable claim")
    background.add_argument("--request", required=True)
    stop = sub.add_parser("cancel", help="Request cancellation using the exact original owner request")
    stop.add_argument("--request", required=True)
    status = sub.add_parser("status", help="Read the exact original stage request's existing result; never run or retry")
    status.add_argument("--request", required=True)
    queue = sub.add_parser("queue", help="Read existing lifecycle reviews or condensation groups; never claim or run")
    queue.add_argument("--stage", choices=("lifecycle", "condense"), default="lifecycle")
    queue.add_argument("--data-root", required=True)
    queue.add_argument("--namespace", required=True)
    export = sub.add_parser("export-memory", help="Export selected versions for a separate owner review")
    export.add_argument("--data-root", required=True)
    export.add_argument("--namespace", required=True)
    export.add_argument("--artifact-id", action="append", required=True)
    export.add_argument("--snapshot-id", required=True)
    export.add_argument("--output", required=True)
    build = sub.add_parser("build-memory", help="Prepare memory using an explicit pinned owner review")
    build.add_argument("--source", required=True)
    build.add_argument("--review-manifest", required=True)
    build.add_argument("--output", required=True)
    build.add_argument("--as-of", type=float, required=True)
    args = parser.parse_args(argv)
    if getattr(args, "request", None):
        # A request file is read, never created, so a relative path is resolved against the working directory.
        args.request = str(Path(args.request).expanduser().resolve())
    try:
        if args.command == "build-memory":
            from .memory_admission import main as prepare_memory

            return prepare_memory(["--input", args.source, "--review-manifest", args.review_manifest, "--output", args.output, "--as-of", str(args.as_of)])
        if args.command == "init":
            result = init_root(args.data_root, args.namespace)
        elif args.command == "export-memory":
            result = export_memory(args.data_root, args.namespace, args.artifact_id, args.snapshot_id, args.output)
        elif args.command == "start-background":
            from ..experience.background_condense import start

            result = start(args.request, status_request)
        elif args.command == "status":
            result = status_request(args.request)
        elif args.command == "cancel":
            result = cancel_request(args.request)
        elif args.command == "queue":
            result = queue_reviews(args.data_root, args.namespace, stage=args.stage)
        else:
            result = run_request(args.request)
        # Bodies, prompts, arguments and raw role outputs remain local.
        allowed = {
            "state",
            "operation_id",
            "namespace",
            "stage",
            "material_state",
            "cost_usd",
            "reason",
            "replayed",
            "automatic_retry_permitted",
            "learning_root",
            "source_sha256",
            "provider_calls",
            "execution_mode",
            "live_execution_ready",
            "path",
            "sha256",
            "count",
            "known_cost_usd",
            "unknown_cost_n",
            "recorded_state",
            "inspection_read_only",
            "inspection_provider_calls",
            "lineage_count",
            "evidence_count",
            "reviews",
            "groups",
            "cancellation_requested",
            "submitted",
            "cause",
            "detail",
        }
        print(json.dumps({k: v for k, v in result.items() if k in allowed}, ensure_ascii=True, allow_nan=False))
        return (
            0
            if args.command in {"status", "queue", "cancel"}
            or result.get("state") in {"completed", "submitted", "initialized_empty_learning_root", "exported_not_admitted"}
            else 2
        )
    except Exception as exc:
        print(
            json.dumps({"state": "rejected", "reason": "owner_request_invalid_or_unavailable", "detail": error_detail(exc), "automatic_retry_permitted": False})
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
