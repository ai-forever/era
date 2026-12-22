"""Explicit operator-owned stage journal with a separately supplied core runner.

This module is not registered as a worker tool. It does not import the core,
alter its global configuration, start a scheduler or call a model. An injected
offline runner exercises orchestration; it is never labelled live execution.
"""

from __future__ import annotations
from collections.abc import Callable

from copy import deepcopy
import json
import math
import uuid
from pathlib import Path
import time

from ..foundation.failure_codes import error_detail
from ..foundation.runtime_io import external_path, is_sha256, publish_new_file
from ..foundation.runtime_io import digest as _digest, write_json as _write, io_path as _io_path
from ..experience.memory_readiness import strict_json


class OwnerEvolutionError(ValueError):
    pass


STAGES = frozenset({"lifecycle", "condense", "revision", "practice_verification"})


def read_stage_status(root: str | Path, *, namespace: str, operation_id: str, expected_request: dict | None = None) -> dict:
    """Inspect existing stage evidence without creating a journal or running core.

    This reports a recorded result, never permission to retry. A leftover running
    receipt cannot establish a live owner and remains unresolved to the reader.
    """
    if not isinstance(namespace, str) or not namespace or len(namespace) > 256:
        raise OwnerEvolutionError("namespace_required")
    if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 512:
        raise OwnerEvolutionError("operation_identity_required")
    path = _io_path(external_path(root) / _digest([namespace, operation_id]))
    base = {"operation_id": operation_id, "automatic_retry_permitted": False}
    if not path.exists():
        return {**base, "state": "not_found"}
    request_path = path / "request.json"
    if not request_path.is_file():
        return {**base, "state": "unknown", "reason": "incomplete_local_record"}
    request = strict_json(request_path.read_text("utf-8"))
    if (
        not isinstance(request, dict)
        or request.get("schema") != "era-owner-stage-request-v1"
        or request.get("operation_id") != operation_id
        or request.get("namespace") != namespace
    ):
        raise OwnerEvolutionError("operation_scope_mismatch")
    if expected_request is not None and _digest(request) != _digest(expected_request):
        raise OwnerEvolutionError("operation_payload_conflict")
    receipt_path = path / "receipt.json"
    if not receipt_path.is_file():
        return {**base, "state": "unknown", "reason": "incomplete_local_record", "request_sha256": _digest(request)}
    raw = receipt_path.read_bytes()
    receipt = strict_json(raw.decode("utf-8"))
    expected = {
        "schema": "era-owner-stage-receipt-v1",
        "operation_id": operation_id,
        "namespace": namespace,
        "stage": request["stage"],
        "source_sha256": request["source_sha256"],
        "learning_root": request["learning_root"],
        "request_sha256": _digest(request),
        "scope_sha256": _digest(request["scope"]),
        "policy_sha256": _digest(request["policy"]),
    }
    if not isinstance(receipt, dict) or any(receipt.get(key) != value for key, value in expected.items()):
        raise OwnerEvolutionError("stage_receipt_binding_mismatch")
    state = receipt.get("state")
    if state not in {"running", "completed", "deferred", "unknown", "not_ready"}:
        raise OwnerEvolutionError("stage_receipt_state_invalid")
    if state in {"completed", "deferred"}:
        result = strict_json((path / "result.json").read_text("utf-8"))
        if not isinstance(result, dict) or receipt.get("result_sha256") != _digest(result) or receipt.get("material_state") != result.get("material_state"):
            raise OwnerEvolutionError("stage_result_binding_mismatch")
    if state == "running":
        return {
            **receipt,
            "state": "unknown",
            "recorded_state": "running",
            "reason": "completion_not_recorded_owner_not_verified",
            "automatic_retry_permitted": False,
        }
    return receipt


def _partial_cost(result: dict) -> dict[str, float | int | None]:
    usage = result.get("usage") or {}
    fields = {}
    for key in ("known_cost_usd", "unknown_cost_n"):
        if key not in usage:
            continue
        value = usage[key]
        if value is None or type(value) is int and value >= 0 or key == "known_cost_usd" and type(value) is float and math.isfinite(value) and value >= 0:
            fields[key] = value
    return fields


class OwnerEvolution:
    def __init__(
        self,
        root: str | Path,
        *,
        learning_root: str | Path,
        learning: bool,
        frozen: bool,
        namespace: str,
        source_sha256: str,
    ) -> None:
        # Deliberately before imports, directory creation or any backend action.
        if learning is not True or frozen is not False:
            raise OwnerEvolutionError("learning_enabled_and_unfrozen_copy_required")
        if not isinstance(namespace, str) or not namespace or len(namespace) > 256:
            raise OwnerEvolutionError("namespace_required")
        if not is_sha256(source_sha256):
            raise OwnerEvolutionError("exact_source_hash_required")
        self.root, self.learning_root = external_path(root), external_path(learning_root)
        if self.root == self.learning_root:
            raise OwnerEvolutionError("separate_journal_and_learning_roots_required")
        self.namespace, self.source_sha256 = namespace, source_sha256
        _io_path(self.root).mkdir(parents=True, exist_ok=True)

    def _path(self, operation_id: str) -> Path:
        if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 512:
            raise OwnerEvolutionError("operation_identity_required")
        return _io_path(self.root / _digest([self.namespace, operation_id]))

    def status(self, operation_id: str) -> dict:
        """Read the saved state of this owner’s lifecycle or consolidation stage."""
        return read_stage_status(self.root, namespace=self.namespace, operation_id=operation_id)

    def run(self, operation_id: str, stage: str, *, scope: dict, policy: dict, runner: Callable[[dict], dict] | None = None) -> dict:
        """Run an explicit owner stage or return the existing receipt for the same request."""
        if stage not in STAGES:
            raise OwnerEvolutionError("unsupported_evolution_stage")
        if not isinstance(scope, dict) or scope.get("namespace") != self.namespace:
            raise OwnerEvolutionError("explicit_stage_scope_required")
        targets = scope.get("target_ids")
        if not isinstance(targets, list) or not targets or any(not isinstance(t, str) or not t for t in targets):
            raise OwnerEvolutionError("explicit_stage_targets_required")
        if not isinstance(policy, dict) or not policy:
            raise OwnerEvolutionError("explicit_existing_stage_policy_required")
        for key in ("max_calls", "max_tokens", "max_items", "max_groups", "max_input_chars", "max_source_chars", "min_co_applied"):
            if key in policy and (type(policy[key]) is not int or policy[key] < 1):
                raise OwnerEvolutionError("invalid_stage_limit")
        if "timeout_s" in policy and (type(policy["timeout_s"]) not in (int, float) or not 0 < policy["timeout_s"] < float("inf")):
            raise OwnerEvolutionError("invalid_stage_timeout")
        if runner is not None and not callable(runner):
            raise OwnerEvolutionError("offline_runner_must_be_callable")
        request = {
            "schema": "era-owner-stage-request-v1",
            "operation_id": operation_id,
            "namespace": self.namespace,
            "stage": stage,
            "source_sha256": self.source_sha256,
            "learning_root": str(self.learning_root),
            "scope": deepcopy(scope),
            "policy": deepcopy(policy),
            "execution_mode": getattr(runner, "execution_mode", "offline_injected") if runner is not None else "live_not_ready",
        }
        try:
            request_hash = _digest(request)
        except (TypeError, ValueError):
            raise OwnerEvolutionError("stage_inputs_must_be_finite_json") from None
        path = self._path(operation_id)
        deadline = scope.get("deadline_unix")
        if (
            not (path / "request.json").exists()
            and deadline is not None
            and (type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= time.time())
        ):
            raise OwnerEvolutionError("original_future_deadline_required")
        path.mkdir(exist_ok=True)
        target = path / "request.json"
        if not target.exists():
            if any(path.iterdir()) and not target.exists():
                raise OwnerEvolutionError("incomplete_claim_requires_review")
            staged = path.parent / (".request-" + uuid.uuid4().hex)
            try:
                _write(staged, request)
                try:
                    publish_new_file(staged, target)
                    claimed = True
                except FileExistsError:
                    claimed = False
            finally:
                staged.unlink(missing_ok=True)
        else:
            claimed = False
        if not claimed:
            if _digest(json.loads(target.read_text(encoding="utf-8"))) != request_hash:
                raise OwnerEvolutionError("operation_payload_conflict")
            return {**self.status(operation_id), "replayed": True, "automatic_retry_permitted": False}
        base = {
            "schema": "era-owner-stage-receipt-v1",
            "operation_id": operation_id,
            "namespace": self.namespace,
            "stage": stage,
            "source_sha256": self.source_sha256,
            "request_sha256": request_hash,
            "scope_sha256": _digest(scope),
            "policy_sha256": _digest(policy),
            "automatic_retry_permitted": False,
            "execution_mode": request["execution_mode"],
            "learning_root": str(self.learning_root),
            "created_at": time.time(),
            "live_execution_ready": request["execution_mode"] == "existing_core_standalone",
            "material_state": "not_established",
        }
        if runner is None:
            receipt = {**base, "state": "not_ready", "reason": "model_role_runner_required", "provider_calls": 0, "cost_usd": None}
            _write(path / "receipt.json", receipt)
            return receipt
        _write(path / "receipt.json", {**base, "state": "running", "cost_usd": None})
        try:
            result = runner(deepcopy(request))
            if (
                not isinstance(result, dict)
                or result.get("material_state") not in {"proposed", "reviewed", "published", "rejected", "unchanged"}
                or not isinstance(result.get("receipts"), list)
                or not isinstance(result.get("lineage"), list)
            ):
                raise OwnerEvolutionError("stage_result_requires_explicit_state_and_evidence")
            if result["material_state"] == "published" and not result.get("publication_receipt"):
                raise OwnerEvolutionError("publication_proof_required")
            _write(path / "result.json", result)
            receipt = {
                **base,
                "state": "deferred" if result.get("stage_state") == "deferred" else "completed",
                "material_state": result["material_state"],
                "result_sha256": _digest(result),
                "cost_usd": result.get("usage", {}).get("cost_usd"),
                **_partial_cost(result),
                "receipt_refs": deepcopy(result["receipts"]),
                "lineage": deepcopy(result["lineage"]),
            }
            _write(path / "receipt.json", receipt)
            return receipt
        except BaseException as exc:
            usage = getattr(runner, "last_usage", None) or {}
            receipt = {
                **base,
                "state": "unknown",
                "reason": "stage_interrupted_or_invalid",
                "cause": error_detail(exc),
                "cost_usd": usage.get("cost_usd"),
                "known_cost_usd": usage.get("known_cost_usd"),
                "unknown_cost_n": usage.get("unknown_cost_n"),
                "material_state": "not_established",
            }
            _write(path / "receipt.json", receipt)
            if not isinstance(exc, Exception):
                raise
            return receipt
