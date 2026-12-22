"""Explicit owner calls into existing learning stages. No worker-facing API."""

from __future__ import annotations
from era.models.model_role_transport import ModelRoleTransport

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import time

from ..foundation.runtime_io import external_path
from ..foundation.runtime_io import digest as _digest, write_json as _write
from .owner_evolution import OwnerEvolutionError


def source_hash() -> str:
    """Bind the exact shipped core code, not a user-supplied version label."""
    root = Path(__file__).resolve().parents[1]
    rows = sorted((p.relative_to(root).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()) for p in root.rglob("*.py"))
    return _digest(rows)


def mark_learning_root(root: str | Path, *, namespace: str, source_sha256: str) -> Path:
    """Mark an already selected, unfrozen external core root; never unfreeze it."""
    from ..foundation import config
    from ..storage import database as db
    from ..experience import operations

    root = external_path(root)
    if root != external_path(config.DATA_DIR) or external_path(config.DB_PATH).parent != root or operations.held_out():
        raise OwnerEvolutionError("selected_learning_database_must_be_external_and_unfrozen")
    target = root / "owner-learning.json"
    if target.exists():
        raise OwnerEvolutionError("learning_root_already_declared")
    _write(
        target,
        {
            "schema": "era-owner-learning-root-v1",
            "namespace": namespace,
            "learning_root": str(root),
            "database": str(external_path(config.DB_PATH)),
            "source_sha256": source_sha256,
            "learning": True,
            "frozen": False,
            "created_at": time.time(),
            "initial_artifacts": db.owner_profile().artifact_count(),
        },
    )
    return target


class ExistingStageRunner:
    """Trusted operator seam. Uses real roles and the existing operation ledger."""

    execution_mode = "existing_core_standalone"

    def __init__(self, transport: ModelRoleTransport) -> None:
        if not getattr(transport, "standalone", False):
            raise OwnerEvolutionError("standalone_role_transport_required")
        self.transport = transport
        self.last_usage: dict | None = None

    def __call__(self, request: dict) -> dict:
        root = external_path(request["learning_root"])
        declared = json.loads((root / "owner-learning.json").read_text("utf-8"))
        database = external_path(declared["database"])
        # The core store is a Postgres schema derived from this path, so the file itself does not exist.
        if database.parent != root:
            raise OwnerEvolutionError("declared_learning_database_missing")
        # Inspect before core connect/migrations, even a falsely labelled clone
        # of a frozen snapshot is not writable through this entrypoint.
        from ..storage.owner_profile import stored_root_is_frozen

        if stored_root_is_frozen(database):
            raise OwnerEvolutionError("selected_database_is_frozen")
        from ..foundation import config, runtime
        from ..storage import database as db
        from ..models import llm
        from ..experience import operations

        if (
            declared.get("schema") != "era-owner-learning-root-v1"
            or declared.get("learning") is not True
            or declared.get("frozen") is not False
            or declared.get("namespace") != request["namespace"]
            or declared.get("source_sha256") != request["source_sha256"]
            or request["source_sha256"] != source_hash()
            or external_path(config.DATA_DIR) != root
            or external_path(config.DB_PATH) != external_path(declared["database"])
            or external_path(config.DB_PATH).parent != root
            or operations.held_out()
        ):
            raise OwnerEvolutionError("selected_learning_database_or_source_mismatch")
        scope, policy = request["scope"], request["policy"]
        deadline = scope.get("deadline_unix")
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or time.time() >= deadline or deadline != self.transport.deadline:
            raise OwnerEvolutionError("original_stage_deadline_required")
        for key in ("max_calls", "max_tokens"):
            if type(policy.get(key)) is not int or policy[key] < 1:
                raise OwnerEvolutionError("explicit_existing_stage_limits_required")
        timeout = policy.get("timeout_s")
        if type(timeout) not in (int, float) or not 0 < timeout < float("inf"):
            raise OwnerEvolutionError("positive_finite_stage_timeout_required")
        args = deepcopy(scope.get("arguments", {}))
        stage, oid = request["stage"], request["operation_id"]
        if self.transport.operation_id != oid or not isinstance(args, dict):
            raise OwnerEvolutionError("stage_operation_binding_mismatch")
        if stage in {"lifecycle", "condense"}:
            if stage == "lifecycle" and "selected_reviews" in args:
                from ..experience.lifecycle import validate_selection as validate_reviews

                selected = validate_reviews(args["selected_reviews"], max_items=policy.get("max_items", 0))
                if scope.get("whole_learning_root") is not False or scope["target_ids"] != [item["review_id"] for item in selected]:
                    raise OwnerEvolutionError("stage_requires_exact_selected_lifecycle_scope")
            elif stage == "condense" and "selected_groups" in args:
                from ..experience.condense import validate_selection as validate_groups

                selected = validate_groups(args["selected_groups"], max_groups=policy.get("max_groups", 0))
                targets = list(dict.fromkeys(ref["artifact_id"] for group in selected for ref in group["source_refs"]))
                if scope.get("whole_learning_root") is not False or scope["target_ids"] != targets:
                    raise OwnerEvolutionError("stage_requires_exact_selected_condensation_scope")
            elif scope.get("whole_learning_root") is not True or scope["target_ids"] != ["*"]:
                raise OwnerEvolutionError("stage_requires_explicit_whole_learning_root_scope")
            expected = ("lifecycle_stage:" if stage == "lifecycle" else "condensation_stage:") + args.get("stage_id", "")
            if oid != expected or not args.get("stage_id"):
                raise OwnerEvolutionError("existing_stage_identity_required")
        elif stage == "revision":
            required = {"artifact_id", "new_body", "author_agent_id", "reason"}
            if (
                not required <= set(args)
                or set(args) - required - {"beacon"}
                or scope["target_ids"] != [args["artifact_id"]]
                or any(not isinstance(args[k], str) for k in required)
            ):
                raise OwnerEvolutionError("explicit_revision_target_and_arguments_required")
        elif stage == "practice_verification":
            if set(args) - {"task_id", "result", "journal"} or not args.get("task_id") or scope["target_ids"] != [args["task_id"]]:
                raise OwnerEvolutionError("explicit_practice_task_required")
        else:
            raise OwnerEvolutionError("unsupported_evolution_stage")
        if db.owner_profile().requires_review():
            raise OwnerEvolutionError("unresolved_core_operation_requires_review")
        caller = runtime.set_caller({"client": "owner-stage", "session": oid, "project": request["namespace"]})
        active = None
        try:
            with (
                self.transport.core_role_configuration(stage),
                llm.role_transport(self.transport),
                llm.call_scope(
                    operation_id=oid,
                    execution_id=oid,
                    phase="mutation",
                    max_calls=policy["max_calls"],
                    max_tokens=policy["max_tokens"],
                    timeout_s=min(policy["timeout_s"], deadline - time.time()),
                ) as active,
            ):
                if stage == "revision":
                    from ..experience import artifact_versions

                    result = artifact_versions.propose(**args, operation_id=oid)
                elif stage == "lifecycle":
                    from ..experience import lifecycle

                    if set(policy) != set(lifecycle.DEFAULT_POLICY) or set(args) not in ({"stage_id"}, {"stage_id", "selected_reviews"}):
                        raise OwnerEvolutionError("complete_existing_lifecycle_policy_required")
                    result = lifecycle.run_stage(args["stage_id"], policy=policy, selected_reviews=args.get("selected_reviews"))
                elif stage == "condense":
                    from ..experience import condense

                    if set(policy) != set(condense.STAGE_POLICY) or set(args) not in ({"stage_id"}, {"stage_id", "selected_groups"}):
                        raise OwnerEvolutionError("complete_existing_condensation_policy_required")
                    result = condense.run_stage(args["stage_id"], policy=policy, selected_groups=args.get("selected_groups"))
                else:
                    from ..experience import practice

                    _, admitted, replay = operations.begin(
                        "owner_practice_verification", "owner_practice_verification:" + oid, {"arguments": args, "policy": policy, "scope": scope}, oid
                    )
                    if not admitted:
                        if replay is None:
                            raise OwnerEvolutionError("core_stage_unresolved")
                        result = replay
                    else:
                        try:
                            verification = practice.verify_task(
                                **args, learn=True, promote=False, checkpoint=lambda value: operations.checkpoint(oid, "practice_verified", value)
                            )
                            result = operations.complete(oid, {"verification": verification, "usage": active.snapshot()})
                        except Exception:
                            operations.fail(oid, "unknown", "practice_verification_interrupted")
                            raise
                snapshot = active.snapshot()
                self.last_usage = snapshot
            _write(self.transport.evidence_dir / "core-result.json", result)
            if not isinstance(result, dict) or result.get("operation_state") in {"unknown", "pending", "failed"}:
                raise OwnerEvolutionError("core_stage_unresolved")
            state, lineage = "unchanged", []
            if stage == "revision" and result.get("created"):
                state = "reviewed" if result.get("quality_accepted") is True else "rejected" if result.get("quality_accepted") is False else "proposed"
                lineage = [{"source_artifact_id": args["artifact_id"], "candidate_id": result.get("candidate_id"), "relation": "supersedes"}]
            elif stage == "condense" and result.get("created"):
                state = "reviewed"
                lineage = [{"source_refs": row["source_refs"], "candidate_id": row["artifact_id"], "relation": "condensed_into"} for row in result["created"]]
            elif stage == "lifecycle" and result.get("reviewed"):
                state = "reviewed"
                lineage = [
                    {"review_id": row.get("review_id"), "decision": row.get("decision"), "candidate_id": row.get("candidate_id")} for row in result["reviewed"]
                ]
            elif stage == "practice_verification":
                verified = result.get("verification")
                state = "reviewed" if isinstance(verified, dict) and verified.get("local_assessments") else "unchanged"
            # A stage receipt is never a query-memory publication receipt.
            output = {
                "material_state": state,
                "receipts": [
                    {"core_operation_id": oid, "result_sha256": _digest(result), "evidence_path": str(self.transport.evidence_dir / "core-result.json")}
                ],
                "lineage": lineage,
                "usage": snapshot,
                "deployed": bool(result.get("deployed", False)),
                "core_status": result.get("status", result.get("mutation_status")),
                "publication_receipt": None,
            }
            if result.get("evaluation_complete") is False or result.get("status") == "completed_with_deferred":
                output["stage_state"] = "deferred"
            if stage == "practice_verification" and (not isinstance(verified, dict) or verified.get("status") != "completed"):
                output["stage_state"] = "deferred"
            return output
        finally:
            if active is not None:
                self.last_usage = active.snapshot()
            runtime.reset_caller(caller)
