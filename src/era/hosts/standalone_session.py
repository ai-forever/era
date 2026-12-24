"""Owner-only standalone session over Era's existing mutable core.

This facade is deliberately separate from the query-only worker MCP API. It
does not certify worker claims or grant access to files: signed observations,
judges, verification, memory admission and borrowing retain their core rules.
One process owns one selected core root. Use dispose() to release handles;
close() also deactivates the session. Neither method destroys stored history.
"""

from __future__ import annotations

from ..core.decision_policy import MemoryMode
from typing import Callable, cast
from ..foundation import operation_metrics
from ..core.decision_policy import decision_mode, memory_mode

from contextlib import contextmanager, nullcontext
from collections.abc import Iterator
from copy import deepcopy
import json
import math
import os
from pathlib import Path
from ..storage import host_journals
import threading
import time
import uuid

from .autonomy import AutonomyService, CoreBackend, cleaned, digest, provision_host_key
from ..models.model_configuration import normalize_model_configuration
from .session_contracts import MAX_TASK_SECONDS
from . import direct_local, order_binding
from ..foundation.runtime_io import external_path, lock_file, unlock_file, write_json
from typing import NotRequired, Self, TypedDict, TYPE_CHECKING

if TYPE_CHECKING:
    from .direct_memory import DirectMemory
    from ..models.model_role_transport import ModelRoleTransport
from .report_receipts import PendingReport, PublicationReceipt
from .owner_lifecycle import ExpiredDelivery as ExpiredDelivery, lease_active, reconcile_publication, release_neutral


class SubmittedReport(TypedDict):
    state: NotRequired[str]
    publication_dispatched: NotRequired[bool]
    reason: NotRequired[str]
    task_result: dict[str, object]
    publication: object
    publication_receipt: PublicationReceipt


_CORE_LOCK = threading.RLock()
# Imported names are re-exported: they are this module's public surface.
from .standalone_setup import SCHEMA, _label, _select, initialize as initialize


class _BoundCore(CoreBackend):
    def __init__(self, owner: StandaloneSession) -> None:
        self.owner = owner

    def check_delivery(self, task: dict) -> None:
        if not self.owner._is_active():
            raise RuntimeError("standalone_task_cancelled_or_expired")
        if not lease_active(task):
            raise ExpiredDelivery(task.get("borrow_id", ""))

    def check_publication(self, task: dict) -> None:
        if task.get("closed_without_learning"):
            raise ValueError("task_closed_without_learning")
        self.check_delivery(task)

    @contextmanager
    def _model_scope(self, operation_id: str) -> Iterator[ModelRoleTransport]:
        from ..models import llm
        from ..models.model_role_transport import ModelRoleTransport

        context = self.owner._operation
        if context is None:
            raise RuntimeError("standalone_model_call_outside_owner_operation")
        deadline = context["deadline"]
        settings: dict = {**self.owner.models, "data_root": str(self.owner.root), "runtime_root": str(self.owner.root / "runtime")}
        # A root-local auth profile is selected normally, never copied.
        settings = deepcopy(settings)
        if settings["model_backend"] == "codex" and not settings["provider_config"].get("codex_use_existing_login"):
            settings["provider_config"].setdefault("codex_home", str(self.owner.root / "codex-fa"))
        transport = ModelRoleTransport(settings, operation_id=operation_id, deadline=deadline, is_active=self.owner._is_active)
        with (
            transport.core_role_configuration("autonomy"),
            llm.role_transport(transport),
            llm.call_scope(
                operation_id=operation_id,
                execution_id=operation_id,
                phase="work",
                max_calls=self.owner.config["max_calls"],
                max_tokens=self.owner.config["max_tokens"],
                timeout_s=max(0.001, deadline - time.time()),
                financial_enforcement=False,
            ),
        ):
            try:
                yield transport
            except Exception as exc:
                # This transport owns every model dispatch for this stage. A prior
                # completed or uncertain send disqualifies a pre-dispatch result.
                if all(row["state"] == "not_dispatched" for row in transport.records):
                    setattr(exc, "era_stage_no_model_dispatch", True)
                raise

    def begin(self, session: dict, envelope: dict, operation_id: str) -> dict:
        with self._model_scope(operation_id):
            return super().begin(session, envelope, operation_id)

    def retrieve(self, session: dict, task: dict, budget: int, query: str | None) -> dict:
        # This is the existing core's addressing scope, not a replacement ID.
        with self._model_scope(task.get("encoding_recovery_operation") or "autonomy-address:" + task["task_id"]):
            return super().retrieve(session, task, budget, query)

    def ground_task_facts(self, session: dict, task: dict, trace: dict) -> dict:
        with self._model_scope(task.get("fact_operation") or "autonomy-facts:" + task["task_id"]) as transport:
            result = super().ground_task_facts(session, task, trace)
            if "decisions" in result:
                result["usage"] = [
                    {k: row.get(k) for k in ("role", "state", "total_tokens", "cost_usd", "financial_status", "elapsed_s")} for row in transport.records
                ]
            return result

    def publish(self, session: dict, task: dict, report: dict, operation_id: str) -> dict:
        if report["outcome"] not in {"success", "failure"}:
            raise ValueError("unresolved_result_cannot_be_published_as_failure")
        with self._model_scope(operation_id):
            return super().publish(session, task, report, operation_id)


class StandaloneSession:
    """Own one local memory and bind work to one identified client session at a time."""

    @staticmethod
    def compare_condition(graph: dict, rule: dict, *, target: str | None = None) -> dict:
        """Preview an instance rule without issuing experience or mutating the session."""
        from ..core.card_contract import compare_instances

        return compare_instances(graph, rule, target=target)

    def __init__(self, config_path: str | Path) -> None:
        path = external_path(config_path)
        config = json.loads(path.read_text("utf-8-sig"))
        if config.get("schema") != SCHEMA:
            raise ValueError("invalid_standalone_configuration")
        self.root = external_path(config["data_root"])
        if path.parent != self.root or external_path(config["learning_root"]) != self.root / "learning":
            raise ValueError("standalone_root_binding_mismatch")
        for field, child in (("runtime_root", "runtime"), ("journal_root", "journals")):
            if external_path(config[field]) != self.root / child:
                raise ValueError("standalone_root_binding_mismatch")
        self.models = normalize_model_configuration(config["model_configuration"])
        if "worker" not in self.models["role_models"]:
            raise ValueError("standalone_worker_model_required")
        for key in ("max_calls", "max_tokens"):
            if type(config.get(key)) is not int or config[key] < 1:
                raise ValueError("standalone_resource_limits_required")
        if type(config.get("recall_advice", False)) is not bool:
            raise ValueError("invalid_recall_advice")
        if any(type(config.get(k, False)) is not bool for k in ("collect_experience", "unbounded_lessons")):
            raise ValueError("invalid_experience_settings")
        self.memory_mode = self._configured_mode(config)
        self.direct = None
        self.config = config
        self._operation: dict | None = None
        recovery_limit = config.get("max_encoding_recoveries", 1)
        if type(recovery_limit) is not int or recovery_limit < 0:
            raise ValueError("invalid_encoding_recovery_limit")
        if type(config.get("task_text_facts", True)) is not bool:
            raise ValueError("invalid_task_text_facts")
        if config.get("task_fact_policy", "fields") not in ("semantic", "fields", "host"):
            raise ValueError("invalid_task_fact_policy")
        if config.get("batch_fact_policy", "host") not in ("host", "fields", "semantic"):
            raise ValueError("invalid_batch_fact_policy")
        self._cancel, self._disposed = threading.Event(), False
        self._cancelled_tasks: set[tuple[str, str]] = set()
        self._lock = threading.RLock()
        self.lock_path = self.root / "owner.lock"
        self.lock_token = uuid.uuid4().hex
        self._owner_lock = self.lock_path.open("a+b")
        try:
            lock_file(self._owner_lock)
        except OSError:
            self._owner_lock.close()
            raise RuntimeError("standalone_root_has_live_owner") from None
        self.service: AutonomyService
        try:
            with _CORE_LOCK:
                from .owner_stage import source_hash

                declared = json.loads((self.root / "learning" / "owner-learning.json").read_text("utf-8"))
                if (
                    json.loads(path.read_bytes()) != config
                    or declared.get("namespace") != config["namespace"]
                    or declared.get("source_sha256") != config["source_sha256"]
                    or config["source_sha256"] != source_hash()
                    or declared.get("frozen") is not False
                    or declared.get("learning") is not True
                ):
                    raise ValueError("standalone_learning_root_mismatch")
                database = self.root / "learning" / "era.db"
                # Select this root before any call that might otherwise touch
                # era.foundation.config first and lazily lock in the default
                # (profile-less) root for this process. snapshot_frozen() does
                # exactly that indirectly (via pg_schema.schema_name), so it must
                # run after _select(), not before it.
                _select(self.root / "learning")
                if host_journals.snapshot_frozen(database):
                    raise ValueError("standalone_learning_root_is_frozen")
                from ..storage.schema_readiness import learning_schema_error

                reason = learning_schema_error(database, namespace=config["namespace"])
                if reason:
                    raise ValueError(reason)
                self._owner_lock.seek(0)
                self._owner_lock.truncate()
                self._owner_lock.write(json.dumps({"pid": os.getpid(), "token": self.lock_token}).encode())
                self._owner_lock.flush()
                self.service = AutonomyService(self.root / "journals", config["namespace"], _BoundCore(self))
                self.service.task_text_facts = config.get("task_text_facts", True)
                self.service.batch_fact_policy = "host" if config.get("batch_fact_policy", "host") == "host" else "semantic"
                self.service.task_fact_policy = "host" if config.get("task_fact_policy") == "host" else "semantic"
                self.host_key_path = provision_host_key(self.service.root)
                with self.service.db:
                    self.service.journal.ensure_limits(database, self.root / "session-binding.json")
                    self.service.db.execute(
                        "CREATE TABLE IF NOT EXISTS standalone_task_interrupts("
                        "session_id TEXT,task_key TEXT,reason TEXT,created_at DOUBLE PRECISION,PRIMARY KEY(session_id,task_key))"
                    )
                    self._cancelled_tasks.update(
                        (row[0], row[1]) for row in self.service.db.execute("SELECT session_id,task_key FROM standalone_task_interrupts")
                    )
                # Pending model profiles cannot select an older policy on reconnect.
                active_path = self.root / "owner-session.json"
                if path != active_path:
                    active = json.loads(active_path.read_text("utf-8-sig"))
                    if self.memory_mode != self._configured_mode(active):
                        raise ValueError("standalone_memory_mode_requires_owner_switch")
                # The canonical file can also have been edited between processes.
                # A task must finish under the policy in which it was opened.
                with self.service.journal.transaction():
                    recorded = self.service.db.execute("SELECT value FROM journal_meta WHERE key='owner_memory_mode'").fetchone()
                    if recorded and recorded[0] != self.memory_mode:
                        self._require_idle_journal()
                    if not recorded or recorded[0] != self.memory_mode:
                        self._record_memory_mode(self.memory_mode)
                from . import shared_graph

                shared_graph.install(self)
                self.direct = self._memory_backend(self.memory_mode)
                binding = self.root / "session-binding.json"
                self.binding = json.loads(binding.read_text("utf-8")) if binding.exists() else None
                if self.binding:
                    self.binding["capabilities"] = sorted(set(self.binding["capabilities"]))
        except BaseException:
            self.dispose()
            raise

    def start(
        self, session_id: str, project_id: str, project_path: str, *, client: str = "codex", build: str = "unqualified", capabilities: list[str] | None = None
    ) -> dict[str, object]:
        """Bind this owner to a client and project. A replay must use the original binding."""
        for value, name in ((session_id, "session_id"), (project_id, "project_id")):
            _label(value, name)
        project = Path(project_path).expanduser()
        if not project.is_absolute():
            raise ValueError("absolute_project_path_required")
        binding = {
            "session_id": session_id,
            "project_id": project_id,
            "project_path": str(project.resolve()),
            "client": client,
            "build": build,
            "capabilities": sorted(set(capabilities or [])),
        }
        with self._lock:
            if self._disposed:
                raise RuntimeError("standalone_session_closed")
            self.service.journal.ensure_owner_connection()
            if self._operation is not None:
                raise RuntimeError("standalone_operation_already_active")
            if self.binding is not None and self.binding["session_id"] == session_id and self.binding != binding:
                raise ValueError("standalone_session_binding_conflict")
            if self.binding is not None and self.binding["session_id"] != session_id:
                if self.service.db.execute("SELECT 1 FROM blocking_stages LIMIT 1").fetchone():
                    raise RuntimeError("standalone_new_session_requires_resolved_operations")
                if self.direct and direct_local.active_tasks(self, self.binding["session_id"]):
                    raise RuntimeError("finish_or_interrupt_active_session_before_switch")
                if self.service.db.execute(
                    "SELECT 1 FROM tasks WHERE session_id=? AND state IN ('running','recovery_required') LIMIT 1",
                    (self.binding["session_id"],),
                ).fetchone():
                    raise RuntimeError("finish_or_interrupt_active_session_before_switch")
            history = self.root / "sessions"
            history.mkdir(exist_ok=True)
            history_path = history / (digest(session_id) + ".json")
            if history_path.exists():
                previous = json.loads(history_path.read_text("utf-8"))
                previous["capabilities"] = sorted(set(previous["capabilities"]))
                if previous != binding:
                    raise ValueError("standalone_session_binding_conflict")
            previous_state = self.service.db.execute("SELECT state FROM sessions WHERE id=?", (session_id,)).fetchone()
            result = self.service.activate(session_id, project_id, str(project), client, build, capabilities or [], learning=True)
            try:
                write_json(history_path, binding)
                write_json(self.root / "session-binding.json", binding)
            except OSError:
                with self.service.db:
                    self.service.db.execute("UPDATE sessions SET state=? WHERE id=?", (previous_state[0] if previous_state else "OFF", session_id))
                raise
            if self.binding is not None and self.binding["session_id"] != session_id:
                old_sid = self.binding["session_id"]
                self.service.off(old_sid)
            self.binding = binding
            return result

    def _sid(self) -> str:
        if self._disposed or not self.binding:
            raise RuntimeError("standalone_session_not_started")
        self.service.journal.ensure_owner_connection()
        return self.binding["session_id"]

    def _is_active(self) -> bool:
        operation, binding = self._operation, self.binding
        if self._cancel.is_set() or self._disposed or operation is None or binding is None:
            return False
        return time.time() < operation["deadline"] and (binding["session_id"], operation["task_key"]) not in self._cancelled_tasks

    @contextmanager
    def _intake_session(self, oid: str) -> Iterator[dict]:
        """Run one FA intake step under the active owner's original role binding."""
        backend = self.service.backend
        if not isinstance(backend, _BoundCore) or backend.owner is not self:
            raise RuntimeError("experience_owner_required")
        session = self.service.session_binding(self._sid(), active=True)
        with backend._model_scope(oid) as transport, backend.caller(session):
            try:
                yield session
            finally:
                if direct_local.local(self) and self._operation and transport.records:
                    sid, key = self._sid(), self._operation["task_key"]
                    self.service._event("local-model:" + digest([sid, key, oid]), sid, key, "fa_dispatch", {"operation": oid})

    @contextmanager
    def _work(self, task_key: str, *, host_observation: bool = False) -> Iterator[str]:
        sid = self._sid()
        # The file lock already excludes other owners of this root. Protect
        # this session's active operation without serializing unrelated work.
        with self._lock:
            row = self.service.db.execute("SELECT * FROM standalone_task_limits WHERE session_id=? AND task_key=?", (sid, task_key)).fetchone()
            if row is None:
                raise ValueError("standalone_task_not_started")
            if not self.direct and not host_observation:
                order_binding.check(self, task_key)
            if self._cancel.is_set() or (sid, task_key) in self._cancelled_tasks or time.time() >= row["deadline"]:
                raise RuntimeError("standalone_task_cancelled_or_expired")
            if self._operation is not None:
                raise RuntimeError("standalone_operation_already_active")
            self._operation = {"task_key": task_key, "deadline": row["deadline"]}
            try:
                from ..core import worker_report

                with (
                    decision_mode(self.memory_mode),
                    operation_metrics.operation_scope(digest([sid, task_key])),
                    worker_report.unbounded() if self.config.get("unbounded_lessons") else nullcontext(),
                ):
                    yield sid
            finally:
                self._operation = None

    def open_task(
        self,
        task_key: str,
        text: str,
        *,
        deadline: float,
        done_criteria: str = "",
        environment: str = "standalone-terminal",
        class_hint: str = "",
        collect_experience: bool | None = None,
    ) -> dict[str, object]:
        """Open a task under its original deadline. A changed replay is rejected."""
        sid = self._sid()
        _label(task_key, "task_key")
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or time.time() >= deadline:
            raise ValueError("original_future_task_deadline_required")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty_task")
        args = {"text": text, "done_criteria": done_criteria, "environment": environment, "class_hint": class_hint}
        if self.direct:
            args["memory_mode"] = self.memory_mode
        elif binding := order_binding.current(text):
            args["work_order_sha256"] = binding
        request_hash = digest(cleaned(args))
        with self._lock, self.service.journal.transaction():
            previous = self.service.db.execute(
                "SELECT deadline,request_hash FROM standalone_task_limits WHERE session_id=? AND task_key=?", (sid, task_key)
            ).fetchone()
            if previous is None and deadline > time.time() + MAX_TASK_SECONDS:
                raise ValueError("standalone_task_deadline_out_of_bounds")
            if previous is None and self.service.db.execute("SELECT 1 FROM blocking_stages LIMIT 1").fetchone():
                raise RuntimeError("standalone_new_task_requires_resolved_operations")
            if previous is not None and (previous[0] != deadline or previous[1] != request_hash):
                if not self.direct:
                    order_binding.check(self, task_key)
                raise ValueError("standalone_task_identity_or_deadline_changed")
            self.service.db.execute(
                "INSERT OR IGNORE INTO standalone_task_limits(session_id,task_key,deadline,request_hash,query_hash) VALUES(?,?,?,?,NULL)",
                (sid, task_key, deadline, request_hash),
            )
            if self.direct:
                enabled = self.config.get("collect_experience", True) if collect_experience is None else collect_experience
                if direct_local.local(self):
                    self.service.session_binding(sid, active=True)
                    if self.binding and self.binding["client"] == "codex-desktop-skill":
                        enabled = False
                return self.direct.start(task_key, text, class_hint, bool(enabled), done_criteria=done_criteria)
            if previous is None:
                self.service._event(
                    "opening:" + digest([self.service.namespace, sid, task_key]),
                    sid,
                    task_key,
                    "task_opening",
                    {"request_hash": request_hash, "deadline": deadline, "request": cleaned(args)},
                )
        with self._work(task_key):
            opened = self.service.begin_task(sid, task_key, text=text, done_criteria=done_criteria, environment=environment, class_hint=class_hint)
            if not self._is_active():
                if not opened.get("report"):
                    self.interrupt_task(task_key, "deadline_or_cancel_before_open_ack")
                raise RuntimeError("standalone_task_cancelled_or_expired")
            from ..core import worker_report

            if not self.binding:
                raise RuntimeError("standalone_session_not_started")
            key = worker_report.context_id(self.binding["project_id"], sid, opened["task_id"], opened["agent_id"])
            from .experience_dialogue import opening

            enabled = self.config.get("collect_experience", True) if collect_experience is None else collect_experience
            return {**opened, "experience_request": opening(self, task_key, opened, key, enabled)}

    def _deliver(self, key: str, payload: dict) -> dict:
        if not self._is_active():
            self.interrupt_task(key, "deadline_or_cancel_before_delivery")
            raise RuntimeError("standalone_task_cancelled_or_expired")
        task = self.service.session_task(self._sid(), key)
        if not lease_active(task):
            raise ExpiredDelivery(task.get("borrow_id", ""))
        if payload.get("artifacts") or payload.get("conditional_previews"):
            # Selection and delivery are separate operations. Another owner
            # can retire a card or a dependency after its first selection.
            session = self.service.session_binding(self._sid(), active=True)
            validate = getattr(self.service.backend, "validate_replay", None)
            if (
                payload.get("borrow_id") != task.get("borrow_id")
                or payload["artifacts"] != task["slice"]["artifacts"]
                or payload.get("conditional_previews") != task["slice"].get("conditional_previews")
                or not callable(validate)
                or not validate(session, task)
            ):
                return {
                    "borrow_id": task["borrow_id"],
                    "artifacts": [],
                    "historical": True,
                    "availability": {"status": "unavailable", "reason": "delivery_changed_or_revoked", "automatic_retry": False},
                }
            if not self._is_active():
                self.interrupt_task(key, "deadline_or_cancel_before_delivery")
                raise RuntimeError("standalone_task_cancelled_or_expired")
        if payload.get("task_fact_verification"):
            return payload
        if task.get("fact_check_limit") is True:
            return {**payload, "task_fact_verification": {"status": "unconfirmed", "reason": "fact_check_limit", "automatic_retry": False}}
        steps = task.get("fact_checks")
        fact_id = steps[-1]["operation"] if isinstance(steps, list) and steps else "autonomy-facts:" + digest([self.service.namespace, self._sid(), key])
        row = self.service.db.execute("SELECT result FROM stages WHERE id=? AND state='complete'", (fact_id,)).fetchone()
        if row:
            facts = json.loads(row[0])
            if facts.get("rejected"):
                reason = "response_schema" if facts["rejected"] == "response_schema" else "task_fact_rejected"
                return {**payload, "task_fact_verification": {"status": "rejected", "reason": reason, "automatic_retry": False}}
            if facts.get("unconfirmed_roles") and (not payload.get("artifacts") or payload.get("partial_instruction")):
                decisions = (facts.get("decisions") or {}).values()
                reason = "independent_readings_disagree" if "independent_readings_disagree" in decisions else "current_evidence_required"
                return {
                    **payload,
                    "task_fact_verification": {
                        "status": "unconfirmed",
                        "reason": reason,
                        "confirm": facts["unconfirmed_roles"],
                        "automatic_retry": False,
                    },
                }
        # A complete, actionable packet is distinct from task success. Never
        # promote a preview, an unresolved choice or an unconfirmed version.
        if payload.get("artifacts") and "ready_to_execute" not in payload:
            from ..foundation import config

            trace = payload.get("selection_trace") or {}
            approved = (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON)
            ready = (
                trace.get("complete_for_known_graph") is True
                and not any(
                    payload.get(k) for k in ("availability", "clarification", "partial_instruction", "missing_actions", "missing_coverage", "historical")
                )
                and all(card.get("status") in approved and not card.get("warning") for card in payload["artifacts"])
            )
            return {**payload, "ready_to_execute": ready}
        return payload

    def query(self, task_key: str, *, budget: int = 6000, query: str | None = None) -> dict[str, object]:
        """Retrieve the task's initial slice. Replays must preserve the query and budget."""
        if self.direct:
            with self._work(task_key):
                return self.direct.query(task_key, budget, query)
        with self._work(task_key) as sid:
            current = self.service.session_task(sid, task_key)
            if current["state"] not in {"running", "recovery_required"}:
                raise ValueError("standalone_task_not_running")
            if current.get("borrow_id") and not lease_active(current):
                # The completed core stage already closed the original failed
                # borrow. Reattach only that durable result. Both finalization
                # and delivery check the replacement's task, owner and expiry.
                pending = current.get("encoding_recovery_pending")
                if not pending or not self.service.db.execute("SELECT 1 FROM stages WHERE id=? AND state='complete'", (pending,)).fetchone():
                    raise ExpiredDelivery(current["borrow_id"])
            if current.get("pending_observation"):
                raise ValueError("observation_refresh_incomplete")
            request_hash = digest({"budget": budget, "query": query})
            with self.service.db:
                row = self.service.db.execute("SELECT query_hash FROM standalone_task_limits WHERE session_id=? AND task_key=?", (sid, task_key)).fetchone()
                if not row or (row[0] is not None and row[0] != request_hash):
                    raise ValueError("standalone_initial_slice_identity_changed")
                self.service.db.execute("UPDATE standalone_task_limits SET query_hash=? WHERE session_id=? AND task_key=?", (request_hash, sid, task_key))
            with operation_metrics.stage("owner_query", retries=int(row[0] is not None)):
                from . import read_dialogue

                return read_dialogue.start(self, sid, task_key, budget, query)

    def answer_clarification(
        self,
        task_key: str,
        *,
        clarification_id: str,
        answer: str | None = None,
        answer_kind: str | None = None,
    ) -> dict:
        """Continue the same read. Explicit unknown asks FA to decide on existing evidence."""
        with self._work(task_key) as sid:
            if self.direct:
                return self.direct.answer_clarification(task_key, clarification_id, answer, answer_kind)
            from . import read_dialogue

            return read_dialogue.resume(self, sid, task_key, clarification_id, answer, answer_kind)

    def review_source(self, artifact: str, version: int) -> dict:
        """Read a candidate as owner, for submission through ordinary Bastion intake."""
        from .shared_graph import review_source

        return review_source(self, artifact, version)

    def reconsider_beacon(self, artifact: str, version: int, *, submit: Callable[..., dict], opened: dict, operation: str, journal: str, result: str) -> dict:
        """Owner-only bridge to ordinary, authenticated Bastion publication."""
        from .shared_graph import reconsider

        return reconsider(self, artifact, version, submit=submit, opened=opened, operation=operation, journal=journal, result=result)

    def preview_batch(self, task_key: str, *, contracts: dict[str, dict]) -> dict:
        """Owner-only shadow analysis of an existing query. Never delivers a card or changes the live borrow."""
        from .batch_preview import preview

        with self._work(task_key) as sid:
            backend = self.service.backend
            if not isinstance(backend, _BoundCore) or backend.owner is not self:
                raise ValueError("standalone_preview_only")
            return preview(backend, sid, task_key, deepcopy(contracts))

    def retry_encoding(self, task_key: str, *, recovery_id: str) -> dict[str, object]:
        """Explicitly recover an unavailable encoding within the original task deadline."""
        with self._work(task_key) as sid:
            if direct_local.local(self):
                raise ValueError("encoding_recovery_not_available_in_fa_mode")
            if self.service is None:
                raise RuntimeError("standalone_session_not_started")
            from . import read_dialogue

            return read_dialogue.retry(self, sid, task_key, recovery_id)

    def follow_up(self, task_key: str, *, observation_event_id: str, query: str, signed: dict | None = None) -> dict[str, object]:
        """Retrieve further material for a recorded observation on the active task."""
        with self._work(task_key) as sid:
            if signed is not None:
                body = signed.get("body")
                if (
                    not isinstance(body, dict)
                    or body.get("task_key") != task_key
                    or body.get("session_id") != sid
                    or body.get("event_id") != observation_event_id
                    or not isinstance(body.get("observation"), dict)
                    or body["observation"].get("event") not in {"observation_source", "tool_result"}
                ):
                    raise ValueError("standalone_host_event_identity_mismatch")
                if not isinstance(query, str) or not query.strip():
                    raise ValueError("follow_up_query_required")
                if not direct_local.local(self):
                    self.service.accept_host_event(signed)
            if direct_local.local(self):
                return direct_local.follow_up(self, sid, task_key, observation_event_id, query, signed)
            return self._deliver(task_key, self.service.follow_up(sid, task_key, observation_event_id=observation_event_id, query=query))

    def clarify_address(self, task_key: str, *, clarification_id: str, choice_id: str) -> dict[str, object]:
        """Resolve a pending address clarification using one of its original choices."""
        with self._work(task_key) as sid:
            if direct_local.local(self):
                raise ValueError("address_clarification_not_available_in_fa_mode")
            return self._deliver(task_key, self.service.clarify_address(sid, task_key, clarification_id=clarification_id, choice_id=choice_id))

    def submit_report(
        self,
        task_key: str,
        *,
        outcome: str,
        journal: str,
        result: str,
        experience_candidates: list[str] | None = None,
        positive_experience: dict | None = None,
        clarification_id: str | None = None,
        clarification_answer: str | None = None,
        application_reports: list[dict[str, object]] | None = None,
        event_id: str | None = None,
        publish: bool | None = None,
    ) -> SubmittedReport | PendingReport:
        """Record the worker's result and optionally request admission. Replay with the same event and inputs."""
        from .report_receipts import report_receipt

        if publish is not None and type(publish) is not bool:
            raise ValueError("publication_choice_must_be_boolean")
        if self.direct:
            with self._work(task_key) as sid:
                payload: dict = dict(outcome=outcome, journal=journal, result=result, application_reports=application_reports)
                if publish is not False:
                    payload.update(experience_candidates=experience_candidates, positive_experience=positive_experience)
                if self.memory_mode == "solo":
                    if clarification_id is not None:
                        payload["clarification_id"] = clarification_id
                    if clarification_answer is not None:
                        payload["clarification_answer"] = clarification_answer
                if direct_local.local(self):
                    return cast(SubmittedReport | PendingReport, direct_local.report(self, sid, task_key, event_id, payload, publish))
                op = digest([sid, task_key, event_id or "report"])
                receipt = self.direct.report(task_key, op, payload)
                if receipt.get("state") != "completed":
                    return cast(PendingReport, receipt)
                return dict(
                    state="completed",
                    task_result={"outcome": outcome, "result": result},
                    publication=receipt,
                    publication_receipt=cast(PublicationReceipt, receipt),
                )

        with self._work(task_key) as sid:
            event_id = event_id or "standalone-result:" + digest([sid, task_key])
            saved = self.service.session_task(sid, task_key)
            from .experience_dialogue import assess

            if clarification_answer is not None:
                from ..core.decision_policy import neutral_answer

                if not clarification_id or not positive_experience or not neutral_answer(clarification_answer):
                    raise ValueError("invalid_clarification_answer")
            experience_candidates, pending = assess(
                self,
                task_key,
                saved,
                event_id,
                outcome=outcome,
                result=result,
                journal=journal,
                positive_experience=positive_experience,
                experience_candidates=experience_candidates,
                clarification_id=clarification_id,
                no_additional_input=clarification_answer is not None,
            )
            if pending is not None:
                return pending
            if saved.get("publication"):
                # The durable decision also covers profiles created before an
                # explicit later request was recorded on a staged report.
                publish = True
            elif publish is None:
                publish = bool(saved.get("publish_requested")) if saved.get("report") else True
            if publish and outcome not in {"unknown", "interrupted"} and not saved.get("borrow_id"):
                raise ValueError("publication_requires_completed_borrow")
            staged = self.service.finish_task(
                sid,
                task_key,
                event_id,
                outcome,
                journal,
                experience_candidates=experience_candidates,
                application_reports=application_reports,
                stage_only=True,
                result=result,
                publish=publish,
            )
            if saved.get("publication"):
                publication = saved["publication"]
            elif saved.get("closed_without_learning") in ("token_limit", "call_limit"):
                publication = "held"
                staged = {**staged, "learning": "held", "reason": saved["closed_without_learning"], "publication_dispatched": False}
            elif not publish or outcome in {"unknown", "interrupted"}:
                publication = "held" if publish else "not_requested"
                staged = {**staged, "outcome": outcome}
                if outcome in {"unknown", "interrupted"}:
                    self.complete_without_learning(task_key, "unassessed_outcome")
            elif not self._is_active() or not lease_active(saved):
                self.complete_without_learning(task_key, "inactive_before_publication")
                publication = "held"
                staged = {**staged, "learning": "held", "reason": "inactive_before_publication"}
            else:
                try:
                    publication = self.service.publish_experience(sid, task_key)
                except (ValueError, RuntimeError) as error:
                    from .publication_hold import hold_local_quota

                    reason = hold_local_quota(self.service, sid, task_key)
                    if reason is not None:
                        staged = {**staged, "learning": "held", "reason": reason, "publication_dispatched": False}
                    elif str(error) in {"standalone_task_cancelled_or_expired", "borrow_no_longer_valid"}:
                        self.complete_without_learning(task_key, "inactive_before_publication")
                        staged = {**staged, "learning": "held", "reason": "inactive_before_publication"}
                    else:
                        raise
                    publication = "held"
            public = report_receipt(staged["task_result"], publication, requested=publish or bool(saved.get("publication")), outcome=outcome)
            public["publication_requested"] = publish
            operation_metrics.observe("owner_report", 0.0, held=int(publication == "held"), rows=len(public.get("accepted_versions") or ()))
            if staged.get("reason"):
                public["reason"] = staged["reason"]
            return {
                **staged,
                "task_result": staged["task_result"],
                "publication": publication,
                "publication_receipt": public,
            }

    def complete_without_learning(self, task_key: str, reason: str) -> dict:
        """Close a recorded task without grading its worker or permitting a future publication."""
        if self.direct:
            return self.direct.close(task_key)
        sid = self._sid()
        with self._lock, self.service.journal.transaction():
            task = self.service.session_task(sid, task_key)
            if not task.get("report") or task.get("publication"):
                raise ValueError("unpublished_report_required")
            if task.get("closed_without_learning"):
                return {"state": "closed", "reason": task["closed_without_learning"]}
            scope = digest([self.service.namespace, sid, task_key])
            if self.service.db.execute("SELECT 1 FROM stages WHERE id=?", ("autonomy-publish:" + scope,)).fetchone():
                raise ValueError("publication_already_started")
            release_neutral(task, reason)
            state = "interrupted" if task["state"] == "interrupted" else "experience_staged"
            self.service._save_task(sid, task_key, {**task, "closed_without_learning": reason}, state)
            return self.service._event("neutral:" + scope, sid, task_key, "closed_without_learning", {"reason": reason})

    def settle_publications(self, *, owner_key_file: str | Path | None = None) -> dict:
        """Repair only operations with durable matching evidence. Never re-send a model request."""
        from .publication_hold import hold_local_quota

        with self._lock:
            sid = self._sid()
            self.service.verify_journal()
            rows = self.service.db.execute("SELECT task_key FROM tasks WHERE session_id=? AND state='experience_staged'", (sid,)).fetchall()
            settled, held, ambiguous = [], [], []
            if owner_key_file is not None:
                from .host_signing import owner_key_matches

                if not owner_key_matches(self.host_key_path, owner_key_file):
                    raise PermissionError("owner_credential_invalid")
            for (key,) in rows:
                try:
                    if reconcile_publication(self.service, sid, key):
                        settled.append(key)
                    elif hold_local_quota(self.service, sid, key):
                        held.append(key)
                except ValueError:
                    ambiguous.append(key)
            if owner_key_file is not None:
                for (key,) in rows:
                    if key in settled or key in ambiguous or key in held:
                        continue
                    oid = "autonomy-publish:" + digest([self.service.namespace, sid, key])
                    if self.service.db.execute("SELECT 1 FROM blocking_stages WHERE id=?", (oid,)).fetchone():
                        try:
                            self.isolate_failed_publication(key, owner_key_file=owner_key_file)
                            held.append(key)
                        except ValueError:
                            ambiguous.append(key)
            return {"settled": settled, "held": held, "ambiguous": ambiguous, "remaining": self.status()["unresolved_operations"]}

    @contextmanager
    def observation_session(self, session_id: str) -> Iterator[None]:
        """Keep this host bound to its session until its observation is recorded."""
        with self._lock:
            if self._sid() != session_id:
                raise PermissionError("host_observation_identity_mismatch")
            yield

    def accept_host_event(self, signed: dict[str, object]) -> dict[str, object]:
        """Only authentic host captures may become evidence; no report->proof cast."""
        with self._lock:
            sid = self._sid()
            body = signed.get("body") if isinstance(signed, dict) else None
            if not isinstance(body, dict) or body.get("session_id") != sid:
                raise ValueError("standalone_host_event_session_mismatch")
            observation = body.get("observation")
            if direct_local.local(self):
                key = _label(body.get("task_key"), "task_key")
                with self._work(key):
                    return direct_local.observation(self, sid, key, signed)
            if isinstance(observation, dict) and observation.get("event") in {"observation_source", "tool_result", "host_steps_v1"}:
                # The host can independently attest the original task using its signed scope.
                with self._work(_label(body.get("task_key"), "task_key"), host_observation=True):
                    return self.service.accept_host_event(signed)
            return self.service.accept_host_event(signed)

    def status(self) -> dict[str, object]:
        """Read the active session, its tasks and the publication policy."""
        with self._lock:
            sid = self._sid()
            state = self.service.status(sid)
            pending = [task["task_key"] for task in state["tasks"] if task["state"] in {"running", "recovery_required"}]
            if len(pending) == 1 and state["status"] != "OFF" and not state["unresolved_operations"]:
                key = pending[0]
                row = self.service.db.execute("SELECT deadline FROM standalone_task_limits WHERE session_id=? AND task_key=?", (sid, key)).fetchone()
                if row and row[0] is not None and row[0] > time.time() and self.service.session_task(sid, key).get("pending_observation"):
                    state.update(
                        reason="observation_refresh_incomplete",
                        next_action="repeat_signed_follow_up_with_same_task_key_query_and_signed_event",
                        task_key=key,
                        automatic_retry=False,
                    )
            if direct_local.local(self):
                state["tasks"].extend(direct_local.active_tasks(self, sid, include_expired=True))
            elif self.direct:
                rows = self.service.db.execute(
                    "SELECT task_key,state FROM fa_tasks WHERE sid=? AND lane=? AND state='running'", (sid, self.direct.lane)
                ).fetchall()
                state["tasks"].extend(dict(task_key=k, state=s) for k, s in rows)
            return {**state, "memory_mode": self.memory_mode, "publication_mode": "adapter_selects", "publication_requested_by_default": True}

    def model_call_summary(self, task_key: str) -> dict[str, object]:
        """Successful Era calls for this task, excluding the external worker."""
        from ..storage import database as db

        with self._lock:
            sid = self._sid()
            if direct_local.local(self):
                rows = list(direct_local.dispatch_records(self, sid, task_key, db.standalone_session_records()))
            else:
                task = self.service.session_task(sid, task_key)
                task_scope = digest([self.config["namespace"], sid, task_key])
                operations = ("autonomy-begin:" + task_scope, "autonomy-address:" + task["task_id"], "autonomy-publish:" + task_scope)
                rows = db.standalone_session_records().completed_model_dispatches(*operations)
        calls = []
        keys = ("backend", "provider", "model")
        for row in rows:
            try:
                meta = json.loads(row["meta"] or "{}")
            except (ValueError, TypeError):
                meta = None
            route = meta.get("model_route") if isinstance(meta, dict) and meta.get("execution_status") == "completed" else None
            call = {"attempt_id": row["id"]}
            for key in keys:
                value = route.get(key) if isinstance(route, dict) else None
                call[key] = value if isinstance(value, str) and value else None
            calls.append(call)
        summary = {}
        for key in keys:
            values = {call[key] for call in calls}
            summary[key] = values.pop() if len(values) == 1 else None
        return {**summary, "model_calls": calls}

    def interrupt_task(self, task_key: str, reason: str = "host_interrupted") -> dict[str, object]:
        """Persist task cancellation and signal any in-flight call for that task.

        A live completion is signalled before waiting for its journal lock.
        """
        sid = self._sid()
        _label(task_key, "task_key")
        _label(reason, "interrupt_reason")
        signal = (sid, task_key)
        previous = signal in self._cancelled_tasks
        if self._operation and self._operation["task_key"] == task_key:
            self._cancelled_tasks.add(signal)
        with self._lock:
            try:
                if direct_local.local(self):
                    with self.service.journal.transaction():
                        result = direct_local.interrupt(self, sid, task_key, reason)
                    self._cancelled_tasks.add(signal)
                    return result
                with self.service.journal.transaction():
                    task = self.service.session_task(sid, task_key)
                    if task.get("publication") or task["state"] == "published":
                        raise ValueError("publication_already_started")
                    if task["state"] == "interrupted":
                        old = self.service.db.execute("SELECT reason FROM standalone_task_interrupts WHERE session_id=? AND task_key=?", signal).fetchone()
                        if old:
                            reason = old[0]
                    self.service.db.execute("INSERT OR IGNORE INTO standalone_task_interrupts VALUES(?,?,?,?)", (sid, task_key, reason, time.time()))
                    target = self.service.cancellation_target(sid, task_key, task)
                    result = self.service.interrupt(sid, "standalone-interrupt:" + digest([sid, task_key]), task_key, reason)
                    release_neutral(target, reason)
                self._cancelled_tasks.add(signal)
                return result
            except Exception:
                if not previous:
                    self._cancelled_tasks.discard(signal)
                raise

    def isolate_failed_publication(self, task_key: str, *, owner_key_file: str | Path | None = None) -> dict[str, object]:
        """Hold one failed publication and release its session after proving no experience was admitted."""
        from era.hosts.publication_hold import isolate

        with self._lock, self.service.lock:
            if self._disposed or self._operation is not None:
                raise RuntimeError("publication_hold_requires_idle_owner")
            return isolate(self.service, self._sid(), _label(task_key, "task_key"), owner_key_file=owner_key_file)

    @staticmethod
    def _configured_mode(config: dict) -> MemoryMode:
        # Only old profiles without this field use the Bastion default. Null
        # must not silently inherit a caller's context variable.
        mode = config.get("memory_mode", "bastion")
        if not isinstance(mode, str):
            raise ValueError("invalid_memory_mode")
        return memory_mode(mode)

    def _record_memory_mode(self, mode: str) -> None:
        self.service.db.execute(
            "INSERT INTO journal_meta(key,value) VALUES('owner_memory_mode',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (mode,),
        )

    def _require_idle_journal(self) -> None:
        from .terminal_profile import assert_journal_idle

        try:
            assert_journal_idle(host_journals.ConfigurationJournal(self.service.db))
        except ValueError as exc:
            if str(exc) == "model_change_requires_closed_tasks":
                raise RuntimeError("standalone_reconfiguration_requires_finished_tasks") from exc
            raise RuntimeError("standalone_reconfiguration_requires_resolved_operations") from exc

    def _memory_backend(self, mode: MemoryMode) -> DirectMemory | None:
        """Use the same selected core and host journal on startup and on switch."""
        if mode == "bastion":
            return None
        from ..storage import database as db
        from .direct_memory import DirectMemory

        with _CORE_LOCK, decision_mode(mode):
            _select(self.root / "learning")
            db.ensure_ready()
            return DirectMemory(self, mode)

    def switch_memory_mode(self, mode: str) -> dict[str, object]:
        """Change only the durable owner policy, without creating a new installation."""
        selected = self._configured_mode({"memory_mode": mode})
        if self._operation is not None:
            raise RuntimeError("standalone_reconfiguration_requires_idle_owner")
        with self._lock:
            return self._install_configuration({**self.config, "memory_mode": selected})

    def reconfigure(self, config_path: str | Path) -> dict[str, object]:
        """Owner-only mode/model change between tasks; memory and history stay bound."""
        path = external_path(config_path)
        candidate = json.loads(path.read_text("utf-8-sig"))
        if path.parent != self.root or not isinstance(candidate, dict):
            raise ValueError("standalone_reconfiguration_identity_mismatch")
        if self._operation is not None:
            raise RuntimeError("standalone_reconfiguration_requires_idle_owner")
        with self._lock:
            return self._install_configuration(candidate)

    def _install_configuration(self, candidate: dict) -> dict[str, object]:
        """The caller holds the session lock until both file and runtime agree."""
        immutable = (
            "schema",
            "data_root",
            "learning_root",
            "runtime_root",
            "journal_root",
            "namespace",
            "source_sha256",
            "max_calls",
            "max_tokens",
            "recall_advice",
            "collect_experience",
            "unbounded_lessons",
            "max_encoding_recoveries",
            "task_text_facts",
            "task_fact_policy",
            "batch_fact_policy",
        )
        if any(candidate.get(key) != self.config.get(key) for key in immutable):
            raise ValueError("standalone_reconfiguration_identity_mismatch")
        previous = self.memory_mode
        selected = self._configured_mode(candidate) if "memory_mode" in candidate else previous
        candidate = {**candidate, "memory_mode": selected}
        models = normalize_model_configuration(candidate["model_configuration"])
        if "worker" not in models["role_models"]:
            raise ValueError("standalone_worker_model_required")
        if self._disposed or self._cancel.is_set() or self._operation is not None:
            raise RuntimeError("standalone_reconfiguration_requires_idle_owner")
        with self.service.lock:
            self.service.journal.ensure_owner_connection()
            self._require_idle_journal()
            # Construct the new adapter before the atomic file replacement.
            # A failed constructor or write leaves the previous runtime live.
            adapter = self.direct if previous == selected else self._memory_backend(selected)
            configs = self.root / "configurations"
            configs.mkdir(exist_ok=True)
            for record in (self.config, candidate):
                saved = configs / (digest(record) + ".json")
                if not saved.exists():
                    write_json(saved, record)
            active = self.root / "owner-session.json"
            with self.service.journal.transaction():
                if previous != selected:
                    self._record_memory_mode(selected)
                write_json(active, candidate)
            self.models = models
            self.config = candidate
            self.direct = adapter
            self.memory_mode = selected
            return {
                "status": "reconfigured",
                "config": str(active),
                "memory_mode": selected,
                "previous_memory_mode": previous,
                "model_backend": models["model_backend"],
                "role_models": deepcopy(models["role_models"]),
            }

    def close(self) -> dict[str, object]:
        """Deactivate the session, cancel pending work and release local ownership."""
        self._cancel.set()
        with self._lock:
            try:
                if direct_local.local(self):
                    for row in direct_local.active_tasks(self, self._sid(), include_expired=True):
                        self.interrupt_task(row["task_key"], "host_closed")
                return self.service.off(self._sid())
            finally:
                self.dispose()

    def dispose(self) -> None:
        """Release handles and cancel pending work. Repeated disposal is harmless."""
        self._cancel.set()
        with self._lock:
            if self._disposed:
                return
            self._disposed = True
            if getattr(self, "service", None) is not None:
                self.service.close()
            from ..storage import database as db

            db.close()
            unlock_file(self._owner_lock)
            self._owner_lock.close()

    def release_between_desktop_commands(self) -> None:
        """Transfer an idle shell command's ownership under the root file lock."""
        from .autonomy import PROCESS_OWNER

        with self._lock:
            if self._disposed or self._operation is not None:
                return
            with self.service.db:
                self.service.db.execute(
                    "DELETE FROM journal_meta WHERE key='process_owner' AND value=? "
                    "AND NOT EXISTS(SELECT 1 FROM blocking_stages) "
                    "AND NOT EXISTS(SELECT 1 FROM tasks WHERE state='recovery_required')",
                    (PROCESS_OWNER,),
                )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.dispose()
