"""Owner-controlled activation of exact reviewed memory imports.

Immutable imports and intent/completion receipts are retained. Readers resolve
one atomically replaced pointer; a pointer switch invalidates old query hashes.
This is not exposed to a worker and never updates source cards or the core database.
"""

from __future__ import annotations

from collections.abc import Iterator

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import time

from .memory_readiness import load_admitted_memory, strict_json
from ..foundation.runtime_io import external_path, io_path as _io_path, lock_file, unlock_file

POINTER_SCHEMA = "era-memory-current-v1"
INTENT_SCHEMA = "era-memory-publication-intent-v1"
COMPLETION_SCHEMA = "era-memory-publication-completion-v1"


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def _write(path: Path, value: object) -> None:
    with os.fdopen(os.open(_io_path(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(_bytes(value))
        stream.flush()
        os.fsync(stream.fileno())
    _sync_parent(path)


def _sync_parent(path: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(Path(path).parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _data_root(config: dict[str, object]) -> Path:
    root = config.get("data_root")
    if not isinstance(root, (str, os.PathLike)):
        raise ValueError("invalid_memory_data_root")
    return external_path(root)


def _pointer_path(config: dict[str, object]) -> Path:
    root = _data_root(config)
    configured = config.get("memory_pointer_path") or root / "memory-current.json"
    if not isinstance(configured, (str, os.PathLike)):
        raise ValueError("invalid_memory_pointer")
    path = external_path(configured)
    if not path.is_relative_to(root):
        raise ValueError("memory_pointer_outside_data_root")
    return path


def _receipt_root(config: dict[str, object]) -> Path:
    return external_path(_data_root(config) / "memory-publication")


def _operation(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("invalid_publication_operation_id")
    return value


@contextmanager
def _lock(config: dict[str, object]) -> Iterator[None]:
    path = external_path(str(_pointer_path(config)) + ".lock")
    descriptor = os.open(_io_path(path), os.O_RDWR | os.O_CREAT, 0o600)
    stream = os.fdopen(descriptor, "r+b")
    locked = False
    try:
        lock_file(stream)
        locked = True
        yield
    finally:
        if locked:
            unlock_file(stream)
        stream.close()


def _read_pointer(config: dict[str, object]) -> tuple[dict[str, str], str]:
    path = _pointer_path(config)
    raw = _io_path(path).read_bytes()
    value = strict_json(raw.decode("utf-8"))
    if not isinstance(value, dict) or value.get("schema") != POINTER_SCHEMA or value.get("namespace") != config["namespace"]:
        raise ValueError("invalid_memory_pointer")
    if not all(isinstance(value.get(field), str) and value[field] for field in ("path", "sha256", "revision")):
        raise ValueError("invalid_memory_pointer")
    operation = _operation(value.get("operation_id"))
    receipts = _receipt_root(config)
    intent = strict_json(_io_path(receipts / (operation + ".intent.json")).read_text("utf-8"))
    if not isinstance(intent, dict) or intent.get("schema") != INTENT_SCHEMA or intent.get("next") != value:
        raise ValueError("memory_pointer_intent_mismatch")
    completion = receipts / (operation + ".complete.json")
    state = "switched_pending_receipt"
    if _io_path(completion).exists():
        done = strict_json(_io_path(completion).read_text("utf-8"))
        if (
            not isinstance(done, dict)
            or done.get("schema") != COMPLETION_SCHEMA
            or done.get("operation_id") != operation
            or done.get("pointer_sha256") != _hash(raw)
        ):
            raise ValueError("memory_pointer_completion_mismatch")
        state = "completed"
    return value, state


def _load_import(
    config: dict[str, object], path: str | Path, expected_sha256: str, revision: str | None = None
) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    root = _data_root(config)
    location = external_path(path)
    if not location.is_relative_to(root / "memory") or location.name != "materials.json":
        raise ValueError("memory_pointer_not_an_import")
    if location.parent.name != expected_sha256:
        raise ValueError("memory_import_hash_path_mismatch")
    receipt = strict_json(_io_path(location.parent / "import-receipt.json").read_text("utf-8"))
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != "era-terminal-memory-import-v1"
        or receipt.get("memory_sha256") != expected_sha256
        or receipt.get("namespace") != config["namespace"]
    ):
        raise ValueError("memory_import_receipt_mismatch")
    source = location.parent / "source.json"
    review = location.parent / "review.json"
    if _hash(_io_path(source).read_bytes()) != receipt.get("source_sha256") or _hash(_io_path(review).read_bytes()) != receipt.get("review_file_sha256"):
        raise ValueError("memory_import_provenance_changed")
    # Evaluate validity windows after checking provenance of this import.
    exported = strict_json(_io_path(source).read_text("utf-8-sig"))
    if not isinstance(exported, dict) or not isinstance(config["namespace"], str) or not isinstance(config["allow_empty_memory"], bool):
        raise ValueError("memory_import_provenance_changed")
    withdrawal = exported.get("withdrawal")
    status, catalog, admission = load_admitted_memory(
        location, config["namespace"], expected_sha256=expected_sha256, allow_empty=config["allow_empty_memory"] or bool(withdrawal)
    )
    if withdrawal is not None:
        if (
            status["state"] != "intentionally_empty"
            or not isinstance(withdrawal, dict)
            or not isinstance(withdrawal.get("reason"), str)
            or not withdrawal["reason"].strip()
            or catalog["source"]["sha256"] != receipt["source_sha256"]
        ):
            raise ValueError("invalid_withdrawal")
        status["withdrawal_previous_sha256"] = withdrawal.get("previous_sha256")
    if receipt.get("revision") != status["revision"]:
        raise ValueError("memory_import_receipt_mismatch")
    if revision is not None and revision != status["revision"]:
        raise ValueError("memory_pointer_revision_mismatch")
    return status, catalog, admission


def current_memory(config: dict) -> dict:
    """Resolve and validate current read inputs. No lock, writes or core access.

    Without a configured pointer, use the exact pinned config as before. A
    configured missing/broken pointer never falls back silently to stale data.
    """
    selected, _, _ = load_current_memory(config)
    return selected


def load_current_memory(config: dict) -> tuple[dict, dict, dict]:
    """Resolve the current revision afresh; return its metadata, catalog and admitted cards."""
    if not config.get("memory_pointer_path"):
        status, catalog, admission = load_admitted_memory(
            config["memory_path"], config["namespace"], expected_sha256=config["memory_sha256"], allow_empty=config["allow_empty_memory"]
        )
        return {"path": status["path"], "sha256": status["sha256"], "revision": status["revision"], "publication_state": "pinned_config"}, catalog, admission
    pointer, state = _read_pointer(config)
    status, catalog, admission = _load_import(config, pointer["path"], pointer["sha256"], pointer["revision"])
    return (
        {
            "path": status["path"],
            "sha256": status["sha256"],
            "revision": status["revision"],
            "publication_state": state,
            "operation_id": pointer["operation_id"],
        },
        catalog,
        admission,
    )


def _previously_published(receipts: Path, target_hash: object) -> bool:
    for path in _io_path(receipts).glob("*.intent.json"):
        intent = strict_json(path.read_text("utf-8"))
        if not isinstance(intent, dict) or intent.get("schema") != INTENT_SCHEMA:
            continue
        pointer = intent.get("next")
        if not isinstance(pointer, dict) or pointer.get("sha256") != target_hash:
            continue
        operation = _operation(intent.get("operation_id"))
        if path.name != operation + ".intent.json" or pointer.get("operation_id") != operation:
            continue
        completion = _io_path(receipts / (operation + ".complete.json"))
        if not completion.is_file():
            continue
        done = strict_json(completion.read_text("utf-8"))
        if (
            isinstance(done, dict)
            and done.get("schema") == COMPLETION_SCHEMA
            and done.get("operation_id") == operation
            and done.get("pointer_sha256") == _hash(_bytes(pointer))
        ):
            return True
    return False


def publish_memory(config: dict, target_config: dict, *, expected_previous_sha256: str | None, operation_id: str, rollback: bool = False) -> dict:
    """CAS an owner pointer to an immutable reviewed import; never blind replay."""
    operation_id = _operation(operation_id)
    pointer_path = _pointer_path(config)
    if Path(config["data_root"]).resolve() != Path(target_config["data_root"]).resolve() or config["namespace"] != target_config["namespace"]:
        raise ValueError("publication_target_scope_mismatch")
    target = _load_import(config, target_config["memory_path"], target_config["memory_sha256"])[0]
    if (
        target["state"] == "intentionally_empty"
        and not rollback
        and (not expected_previous_sha256 or target.get("withdrawal_previous_sha256") != expected_previous_sha256)
    ):
        raise ValueError("explicit_withdrawal_required")
    receipts = _receipt_root(config)
    with _lock(config):
        _io_path(receipts).mkdir(exist_ok=True)
        intent_path = receipts / (operation_id + ".intent.json")
        if _io_path(intent_path).exists():
            raise ValueError("publication_operation_already_exists")
        previous = None
        previous_operation = None
        if _io_path(pointer_path).exists():
            pointer, state = _read_pointer(config)
            if state != "completed":
                raise ValueError("previous_publication_requires_recovery")
            previous = pointer["sha256"]
            previous_operation = pointer["operation_id"]
        elif config.get("memory_pointer_path"):
            raise ValueError("configured_memory_pointer_missing")
        else:
            previous = config.get("memory_sha256")
        if previous != expected_previous_sha256:
            raise ValueError("memory_publication_previous_hash_conflict")
        if rollback:
            # The target must have been installed and published previously;
            # rollback cannot be a disguise for a new unreviewed publication.
            if not _previously_published(receipts, target["sha256"]):
                raise ValueError("rollback_target_not_previously_published")
        value = {
            "schema": POINTER_SCHEMA,
            "namespace": config["namespace"],
            "path": target["path"],
            "sha256": target["sha256"],
            "revision": target["revision"],
            "operation_id": operation_id,
        }
        intent = {
            "schema": INTENT_SCHEMA,
            "operation_id": operation_id,
            "action": "rollback" if rollback else "publish",
            "previous_sha256": previous,
            "previous_operation_id": previous_operation,
            "next": value,
            "created_at": time.time(),
        }
        _write(intent_path, intent)
        temporary = pointer_path.with_name(pointer_path.name + "." + operation_id + ".tmp")
        _write(temporary, value)
        os.replace(_io_path(temporary), _io_path(pointer_path))
        _sync_parent(pointer_path)
        _write(
            receipts / (operation_id + ".complete.json"),
            {
                "schema": COMPLETION_SCHEMA,
                "operation_id": operation_id,
                "pointer_sha256": _hash(_bytes(value)),
                "completed_at": time.time(),
                "recovered": False,
            },
        )
    return {
        "status": "completed",
        "action": intent["action"],
        "operation_id": operation_id,
        "pointer_path": str(pointer_path),
        "memory": value,
        "previous_sha256": previous,
        "paid_calls": 0,
    }


def recover_publication(config: dict, operation_id: str) -> dict:
    """Record only a switch already proven by its exact current pointer."""
    operation_id = _operation(operation_id)
    with _lock(config):
        value, state = _read_pointer(config)
        if value["operation_id"] != operation_id:
            raise ValueError("publication_not_current_no_replay")
        _load_import(config, value["path"], value["sha256"], value["revision"])
        if state != "completed":
            _write(
                _receipt_root(config) / (operation_id + ".complete.json"),
                {
                    "schema": COMPLETION_SCHEMA,
                    "operation_id": operation_id,
                    "pointer_sha256": _hash(_bytes(value)),
                    "completed_at": time.time(),
                    "recovered": True,
                },
            )
    return {"status": "completed", "operation_id": operation_id, "recovered": state != "completed", "paid_calls": 0}
