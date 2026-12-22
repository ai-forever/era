"""Durable managed-terminal checkpoints, with no prompt or credential content."""

from __future__ import annotations

import json
import hashlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .standalone_session import StandaloneSession
import os
from pathlib import Path
import time
import uuid

from ..foundation.runtime_io import canonical, lock_file, unlock_file, write_json


class ChatLifecycle:
    def __init__(self, root: str | Path, project: str | Path, config_path: str | Path, *, resume: bool = False) -> None:
        self.root = Path(root)
        self.path = self.root / "chat-lifecycle.json"
        self.lock = (self.root / "chat-lifecycle.lock").open("a+b")
        self.locked = False
        try:
            lock_file(self.lock)
            self.locked = True
            self.pending = self.root / "chat-lifecycle.pending.json"
            self._recover_pending()
            previous = json.loads(self.path.read_text("utf-8")) if self.path.exists() else None
            if previous is not None:
                if not resume:
                    raise RuntimeError("chat_resume_required")
                if previous.get("config_sha256"):
                    if previous["config"] != str(config_path) or hashlib.sha256(Path(config_path).read_bytes()).hexdigest() != previous["config_sha256"]:
                        raise ValueError("chat_resume_use_recorded_config: " + previous["config"])
                if previous.get("project") != str(project) and previous.get("phase") != "closed":
                    raise ValueError("chat_resume_project_mismatch")
                if previous.get("unresolved_turn") or previous.get("phase") in {"turn_dispatching", "turn_running", "interrupting", "recovery_required"}:
                    raise RuntimeError("chat_resume_requires_resolved_turn")
            elif resume:
                raise RuntimeError("chat_resume_checkpoint_missing")
            history = self.root / "chat-history"
            history.mkdir(exist_ok=True)
            identity = uuid.uuid4().hex
            self.events = history / (identity + ".jsonl")
            self.value = {
                "schema": "era-chat-lifecycle-v1",
                "run_id": identity,
                "previous_run_id": previous.get("run_id") if previous else None,
                "previous_phase": previous.get("phase") if previous else None,
                "previous_project": previous.get("project") if previous else None,
                "project": str(project),
                "config": str(config_path),
                "pid": os.getpid(),
                "created_at": time.time(),
                "unresolved_turn": False,
                "resume_requested": bool(resume),
                "automatic_replay": False,
            }
            if previous and previous.get("config_sha256"):
                self.value["config_sha256"] = previous["config_sha256"]
            elif Path(config_path).is_file():
                self.value["config_sha256"] = hashlib.sha256(Path(config_path).read_bytes()).hexdigest()
            self.record("starting")
        except BaseException:
            self.release()
            raise

    def _recover_pending(self) -> dict | None:
        if not self.pending.exists():
            return None
        entry = json.loads(self.pending.read_text("utf-8"))
        value, offset = entry["value"], entry["offset"]
        identity = value["run_id"]
        if uuid.UUID(identity).hex != identity:
            raise ValueError("invalid_chat_journal_id")
        events = self.root / "chat-history" / (identity + ".jsonl")
        line = (canonical(value) + "\n").encode("utf-8")
        with events.open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell() < offset:
                raise RuntimeError("chat_history_shorter_than_checkpoint")
            stream.seek(offset)
            tail = stream.read()
            if not line.startswith(tail):
                raise RuntimeError("chat_history_checkpoint_conflict")
            if tail != line:
                stream.write(line[len(tail) :])
                stream.flush()
                os.fsync(stream.fileno())
        write_json(self.path, value)
        self.pending.unlink()
        return value

    def record(self, phase: str, **details: dict | list | str | int | float | bool | None) -> dict:
        """Persist the next lifecycle phase and recover the same durable state on exact replay."""
        recovered = self._recover_pending()
        if recovered:
            self.value = recovered
            if recovered["phase"] == phase and all(recovered.get(k) == v for k, v in details.items()):
                return dict(recovered)
        value = {**self.value, **details, "phase": phase, "updated_at": time.time()}
        offset = self.events.stat().st_size if self.events.exists() else 0
        write_json(self.pending, {"offset": offset, "value": value})
        saved = self._recover_pending()
        if saved is None:
            raise RuntimeError("chat_lifecycle_record_missing")
        self.value = saved
        return dict(self.value)

    def release(self) -> None:
        """Release the lifecycle file lock held by this chat owner."""
        if self.lock.closed:
            return
        if self.locked:
            unlock_file(self.lock)
        self.lock.close()


def reconcile_turn(owner: StandaloneSession, sid: str, key: str | None, *, reason: str | None = None) -> dict:
    """Inspect an exact turn. A confirmed stop can release a read, never repeat a submission."""
    from .report_receipts import report_receipt
    from .owner_lifecycle import reconcile_publication

    service = owner.service
    service.verify_journal()
    result: dict = {"session_id": sid, "task_key": key, "automatic_replay": False, "unresolved_turn": False}
    row = service.db.execute("SELECT state FROM tasks WHERE session_id=? AND task_key=?", (sid, key)).fetchone()
    task = service.session_task(sid, key, active=False) if row and key is not None else {}
    if key and task.get("report") and not task.get("publication") and reason and service.status(sid)["status"] != "OFF":
        if reconcile_publication(service, sid, key):
            task = service.session_task(sid, key, active=False)
    if task.get("report"):
        event = service.db.execute("SELECT event_id,seq,chain FROM events WHERE session_id=? AND task_key=? AND kind='task_result'", (sid, key)).fetchone()
        if not event:
            raise ValueError("turn_receipt_missing")
        requested = bool(task.get("publish_requested") or task.get("publication"))
        receipt = report_receipt(
            {"event_id": event[0], "seq": event[1], "sha256": event[2]},
            task.get("publication") or ("held" if requested else "not_requested"),
            requested=requested,
            outcome=task["report"]["outcome"],
        )
        if not task.get("publication") and requested:
            receipt["reason"] = task.get("closed_without_learning") or "publication_not_confirmed"
        result["publication_receipt"] = receipt
    blocked = [row[0] for row in service.db.execute("SELECT id FROM blocking_stages")]
    # Finishing a worker turn is not proof of what happened in a failed
    # operation. Leave the checkpoint visible until explicit owner resolution.
    if blocked and task and key and reason == "owner_confirmed_worker_stopped" and not task.get("report"):
        from .autonomy import digest

        scope = digest([service.namespace, sid, key])
        if all(
            op in {"autonomy-facts:" + scope, "autonomy-begin:" + scope, "autonomy-slice:" + scope} or op.startswith("autonomy-facts:" + scope + ":")
            for op in blocked
        ):
            owner.interrupt_task(key, reason=reason)
            remaining = [row[0] for row in service.db.execute("SELECT id FROM blocking_stages")]
            if remaining:
                return {**result, "state": "recovery_required", "unresolved_turn": True, "unresolved_operations": remaining}
            return {**result, "state": "interrupted", "interrupted_stages": blocked}
    if blocked:
        return {**result, "state": "recovery_required", "unresolved_turn": True, "unresolved_operations": blocked}
    if not task or key is None:
        return {**result, "state": "no_task"}
    if task.get("report"):
        if reason and not task.get("publication") and not task.get("closed_without_learning") and task.get("publish_requested"):
            owner.complete_without_learning(key, reason)
        return {**result, "state": "report_recorded"}
    if task["state"] in {"running", "recovery_required"} and reason:
        owner.interrupt_task(key, reason=reason)
        return {**result, "state": "interrupted"}
    return {**result, "state": task["state"], "unresolved_turn": task["state"] in {"running", "recovery_required"}}


def review_turn(config_path: str | Path, project: str | Path, *, resolve: bool = False, confirmed_stopped: bool = False) -> dict:
    """Only the owner CLI may reconcile a stopped worker while holding the lifecycle lock."""
    from .standalone_session import StandaloneSession

    if resolve and not confirmed_stopped:
        raise ValueError("confirm_worker_stopped_required")
    path = Path(config_path).resolve()
    config = json.loads(path.read_text("utf-8-sig"))
    if config.get("schema") != "era-standalone-session-v1":
        raise ValueError("standalone_chat_recovery_required")
    cursor = ChatLifecycle.__new__(ChatLifecycle)
    cursor.root = Path(config["data_root"])
    cursor.lock = (cursor.root / "chat-lifecycle.lock").open("a+b")
    cursor.locked = False
    try:
        lock_file(cursor.lock)
        cursor.locked = True
        cursor.path = cursor.root / "chat-lifecycle.json"
        cursor.pending = cursor.root / "chat-lifecycle.pending.json"
        cursor._recover_pending()
        row = cursor.value = json.loads(cursor.path.read_text("utf-8"))
        if row.get("config") != str(path) or row.get("config_sha256") != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError("chat_resume_use_recorded_config")
        if row.get("project") != str(Path(project).resolve()):
            raise ValueError("chat_resume_project_mismatch")
        cursor.events = cursor.root / "chat-history" / (uuid.UUID(row["run_id"]).hex + ".jsonl")
        if not cursor.events.is_file() or json.loads(cursor.events.read_text("utf-8").splitlines()[-1]) != row:
            raise ValueError("chat_history_checkpoint_conflict")
        sid = row.get("thread_id")
        key = "codex-turn:" + row["turn_id"] if row.get("turn_id") else None
        owner = StandaloneSession(path)
        try:
            binding = owner.binding or {}
            if not sid or binding.get("session_id") != sid or binding.get("client") != "codex-era-terminal" or binding.get("project_path") != row["project"]:
                raise ValueError("chat_resume_binding_mismatch")
            if not key and owner.service.db.execute("SELECT 1 FROM tasks WHERE session_id=? AND state IN ('running','recovery_required')", (sid,)).fetchone():
                raise ValueError("chat_missing_turn_identity")
            outcome = reconcile_turn(owner, sid, key, reason="owner_confirmed_worker_stopped" if resolve else None)
            if resolve and not outcome["unresolved_turn"]:
                cursor.record("closed", unresolved_turn=False, owner_resolution=outcome["state"], owner_confirmed_worker_stopped=True)
            elif not resolve and (row.get("unresolved_turn") or row["phase"] in {"turn_dispatching", "turn_running", "interrupting", "recovery_required"}):
                outcome["unresolved_turn"] = True
            return outcome
        finally:
            owner.release_between_desktop_commands()
            owner.dispose()
    finally:
        cursor.release()
