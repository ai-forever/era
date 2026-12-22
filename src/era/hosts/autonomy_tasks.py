"""Task envelope, memory slice delivery and result publication of the session service."""

from __future__ import annotations

import json
import time

from ..foundation.task_fact_protocol import ACTION_CONFIRMATIONS, BATCH_FIELDS
from ..core import semantic_decision, batch_policy
from ..core.task_facts import TASK_FACT_TTL_S
from ..foundation.autonomy_journal import canonical, cleaned, digest, _label
from ..foundation.task_status import TaskOutcome
from .autonomy_core import DELIVERY_LEVELS
from .autonomy_host_events import AutonomyHostEvents
from .autonomy_backend import CoreBackend
from .query_backends import JournalOnlyBackend
from ..foundation.runtime_io import is_sha256


class AutonomyTasks(AutonomyHostEvents):
    """Runs one task through begin, slice, delivery, report and publication."""

    # Owner choice: establish card preconditions that the trusted task text states (see _ground_task_facts).
    task_text_facts: bool = True

    def _task_backend(self) -> CoreBackend:
        if isinstance(self.backend, JournalOnlyBackend):
            raise ValueError("task_backend_required")
        return self.backend

    def begin_task(
        self,
        session_id: str,
        task_key: str,
        text: str,
        done_criteria: str = "",
        environment: str = "",
        agent_id: str | None = None,
        task_id: str | None = None,
        eligible_versions: dict[str, int] | None = None,
        protocol: str = "addressed-v1",
        situation: dict | None = None,
        class_hint: str = "",
    ) -> dict:
        """Register the task envelope and return its saved core binding. An existing key requires matching input."""
        if isinstance(situation, dict) and ("selected_address" in situation or "route_choices" in situation):
            raise ValueError("address_choice_requires_offered_clarification")
        session = self._session(session_id)
        _label(task_key, "task_key")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty_task")
        envelope = cleaned(
            dict(
                text=text,
                done_criteria=done_criteria,
                environment=environment,
                agent_id=agent_id,
                task_id=task_id,
                eligible_versions=eligible_versions,
                protocol=protocol,
                situation=self._trusted_situation(situation, session_id=session_id, task_key=task_key),
                class_hint=class_hint,
            )
        )
        old = self.db.execute("SELECT body FROM tasks WHERE session_id=? AND task_key=?", (session_id, task_key)).fetchone()
        if old:
            saved = json.loads(old[0])
            if saved["envelope"] != envelope:
                raise ValueError("task_idempotency_conflict")
            if not saved.get("pending_begin"):
                if saved.get("slice", {}).get("artifacts"):
                    checked = self._trusted_situation(saved["situation"], session_id=session_id, task_key=task_key)
                    validate = getattr(self.backend, "validate_replay", None)
                    if checked != saved["situation"] or not self._preconditions_hold(saved, checked) or (validate and not validate(session, saved)):
                        # Reopening with the same key is also a delivery path.
                        # Redact the response only; retain the immutable record.
                        saved["slice"] = {
                            "borrow_id": saved["borrow_id"],
                            "artifacts": [],
                            "historical": True,
                            "availability": {"status": "unavailable", "reason": "delivery_changed_or_revoked", "automatic_retry": False},
                        }
                return saved
        operation_id = "autonomy-begin:" + digest([self.namespace, session_id, task_key])
        if not old:
            self._save_task(session_id, task_key, {"envelope": envelope, "pending_begin": True}, "recovery_required")
        try:
            admitted = self._stage(operation_id, envelope, lambda: self._task_backend().begin(session, envelope, operation_id))
        except Exception:
            evidence = self.db.execute("SELECT state FROM stages WHERE id=?", (operation_id,)).fetchone()
            if evidence and evidence[0] == "not_dispatched":
                self._save_task(session_id, task_key, {"envelope": envelope, "pending_begin": True}, "failed")
            raise
        body = {
            "envelope": envelope,
            "batch_fact_policy": "host" if self.batch_fact_policy == "host" else "semantic",
            "task_fact_policy": "host" if self.task_fact_policy == "host" else "semantic",
            "task_id": admitted["task_id"],
            "agent_id": admitted["agent_id"],
            "passport": admitted.get("passport", {}),
            "situation": envelope["situation"],
            "borrow_id": "",
        }
        with self._journal_transaction():
            self._save_task(session_id, task_key, body, "running")
            self._event(operation_id, session_id, task_key, "task_started", body)
        return body

    @staticmethod
    def _preconditions_hold(task: dict, situation: dict) -> bool:
        from ..experience.beacon import batch_action_allowed, evaluate_condition

        facts = batch_policy.applicable_facts(situation)
        if any(not batch_action_allowed((card.get("beacon") or {}).get("pre", []), facts) for card in task["slice"].get("artifacts", [])):
            return False
        return all(
            evaluate_condition(condition, facts)["state"] == "true"
            for card in task["slice"].get("artifacts", [])
            for condition in (card.get("beacon") or {}).get("pre", [])
        )

    def get_slice(self, session_id: str, task_key: str, budget: int = 6000, query: str | None = None) -> dict:
        """Return the task's recorded selection or request its first delivery within the given budget."""
        session, task = self._session(session_id), self._task(session_id, task_key)
        if task.get("pending_observation"):
            raise ValueError("observation_refresh_incomplete")
        if task.get("slice"):
            opened = self._open_recovery(session_id, task_key, task)
            if opened:
                if task["state"] not in {"running", "recovery_required"}:
                    raise ValueError("encoding_recovery_task_not_running")
                reply = self._resume_encoding(session_id, task_key, session, task, *opened)
                if reply.get("encoding_recovery", {}).get("status") == "protocol_failure":
                    return task["initial_unavailable"]
                return {k: v for k, v in reply.items() if k != "encoding_recovery"}
            return self._current_slice(session_id, task_key, session, task)
        operation_id = "autonomy-slice:" + digest([self.namespace, session_id, task_key])
        # Lifecycle state changes on owner restart. It is not part of a memory
        # request's identity and must not invalidate an already durable result.
        stable_task = {key: task[key] for key in ("envelope", "task_id", "agent_id", "situation", "borrow_id")}
        result = self._stage(
            operation_id, {"task": stable_task, "budget": budget, "query": query}, lambda: self._task_backend().retrieve(session, task, budget, query)
        )
        if "autonomy_context" in result:
            task["situation"] = result["autonomy_context"]
            result = result["payload"]
        if not result.get("borrow_id"):
            raise RuntimeError("borrow_receipt_missing")
        task["borrow_id"], task["slice"] = result["borrow_id"], result
        self._plan_fact_check(session_id, task_key, task)
        if result.get("availability"):
            task["slice_request"] = {"budget": budget, "query": query}
        with self._journal_transaction():
            self._save_task(session_id, task_key, task, task["state"])
            self._event(operation_id, session_id, task_key, "slice_prepared", result)
        grounded = self._ground_task_facts(session_id, task_key, session)
        return self._reporting_slice(session_id, task_key, task) if grounded is None else grounded

    def _current_slice(self, session_id: str, task_key: str, session: dict, task: dict) -> dict:
        fact_scope = "autonomy-facts:" + digest([self.namespace, session_id, task_key])
        if self.db.execute("SELECT 1 FROM blocking_stages WHERE id=? OR id LIKE ?", (fact_scope, fact_scope + ":%")).fetchone():
            raise RuntimeError("fact_verification_unresolved_interrupt_task")
        if (task.get("fact_checks") or [{}])[-1].get("state") in {"pending", "projected"}:
            self._ground_task_facts(session_id, task_key, session)
            task = self._task(session_id, task_key)
        checked = self._trusted_situation(task["situation"], session_id=session_id, task_key=task_key)
        if checked != task["situation"]:
            return self.refresh(session_id, task_key, "expiry:" + digest([task["borrow_id"], task["slice"].get("revision"), checked]), checked)
        # A pre-upgrade owner may have committed the projection but not
        # invalidated its slice. Validate preconditions even if the proof is current.
        if not self._preconditions_hold(task, checked):
            return self.refresh(session_id, task_key, "repair:" + digest([task["borrow_id"], task["slice"].get("revision"), checked]), checked)
        validate = getattr(self.backend, "validate_replay", None)
        if (task["slice"].get("artifacts") or task["slice"].get("conditional_previews")) and validate and not validate(session, task):
            return {
                "borrow_id": task["borrow_id"],
                "artifacts": [],
                "historical": True,
                "availability": {"status": "unavailable", "reason": "delivery_changed_or_revoked", "automatic_retry": False},
            }
        return self._reporting_slice(session_id, task_key, task)

    def _ground_task_facts(self, session_id: str, task_key: str, session: dict) -> dict | None:
        """Establish blocked preconditions that the task text states, then refresh the delivery.

        The task text is the host's own instruction. Each fact keeps the exact quote that supports it, and it is
        checked again against the recorded task whenever it is used. Returns None when nothing was established.
        """
        ground = getattr(self.backend, "ground_task_facts", None)
        task = self._task(session_id, task_key)
        step = (task.get("fact_checks") or [{}])[-1]
        if step.get("state") not in {"pending", "projected"}:
            return None
        if task["state"] not in {"running", "recovery_required"} or task.get("pending_observation"):
            raise ValueError("fact_verification_requires_active_slice")
        if (
            step["task_id"] != task["task_id"]
            or step["borrow_id"] != task["borrow_id"]
            or step["answer"] != task.get("intent_answer")
            or step["revision"] != task["slice"].get("revision")
            or step["task_sha256"] != digest(task["envelope"]["text"])
        ):
            raise ValueError("fact_verification_binding_changed")
        verify_lease = getattr(self.backend, "check_delivery", None)
        if verify_lease:
            verify_lease(task)
        operation_id = step["operation"]
        if step["state"] == "projected":
            return self._refresh(session_id, task_key, operation_id + ":refresh", task["situation"])
        if not self.task_text_facts or not callable(ground):
            raise ValueError("fact_verification_unavailable")
        trace = task["slice"]["selection_trace"]
        blocked = step["blocked"]
        trace = {
            **trace,
            "precondition_rejections": {
                card: [row for row in trace["precondition_rejections"][card] if row.get("fact") in names] for card, names in blocked.items()
            },
        }
        scope = digest([self.namespace, session_id, task_key])
        require_host = self.batch_fact_policy == "host" or task.get("batch_fact_policy") == "host"
        if require_host:
            task = {**task, "batch_fact_policy": "host"}
        if self.task_fact_policy == "host":
            task = {**task, "task_fact_policy": "host"}
        payload = {k: v for k, v in step.items() if k != "state"}
        task = {**task, "fact_operation": operation_id}
        result = self._stage(operation_id, payload, lambda: {**ground(session, task, trace), "observed_at": time.time()})
        if verify_lease:
            verify_lease(task)
        accepted = [
            item for item in result.get("facts") or [] if item["fact"] not in ACTION_CONFIRMATIONS and not (require_host and item["fact"] in BATCH_FIELDS)
        ]
        batch_read = "batch" in result.get("readings", {})
        observed = result["observed_at"]
        expires = observed + TASK_FACT_TTL_S
        task = self._task(session_id, task_key)
        if task["state"] not in {"running", "recovery_required"} or task["fact_checks"][-1] != step:
            raise ValueError("fact_verification_no_longer_current")
        step = task["fact_checks"][-1]
        situation = json.loads(canonical(task["situation"]))
        for item in accepted:
            projection = {"fact": item["fact"], "value": item["value"], "observed_at": observed, "expires_at": expires, "source": item["source"]}
            if item["fact"] in task.get("fact_observed_through", {}) or item["fact"] in situation.get("fact_evidence", {}) or time.time() > expires:
                continue
            if item["source"].get("policy") != semantic_decision.POLICY:
                continue
            binding = semantic_decision.binding(item["source"], item["value"])
            projection["value_binding"] = binding
            projection["operation"] = operation_id
            receipt = self._event("task-fact:" + digest([scope, item["fact"]]), session_id, task_key, "fact_projection", projection)
            situation.setdefault("facts", {})[item["fact"]] = item["value"]
            situation.setdefault("fact_evidence", {})[item["fact"]] = {
                "receipt": {"namespace": self.namespace, "event_id": receipt["event_id"], "sha256": receipt["sha256"]},
                "observed_at": observed,
                "expires_at": expires,
                "adapter_policy": semantic_decision.POLICY,
            }
        if batch_read and not BATCH_FIELDS.intersection(situation.get("facts", {})):
            self._apply_batch_policy(situation, session_id, task_key)
        if not accepted and not situation.get("batch_restriction"):
            step.update(state="complete", final_revision=task["slice"].get("revision"))
            self._save_task(session_id, task_key, task, task["state"])
            return None
        step["state"] = "projected"
        task["situation"] = situation
        self._save_task(session_id, task_key, task, task["state"])
        return self._refresh(session_id, task_key, operation_id + ":refresh", situation)

    def _open_recovery(self, sid: str, key: str, task: dict) -> tuple[str, dict] | None:
        """Resolve exactly one unacknowledged claim, including a previous owner's commit gap."""
        pending = task.get("encoding_recovery_pending")
        finishing = task.get("encoding_recovery_finishing")
        initial = task.get("initial_unavailable")
        if not (pending or finishing or (initial and not task.get("encoding_recovery_result_id"))):
            return None
        rows = self.db.execute(
            "SELECT c.event_id,c.body FROM events c WHERE c.session_id=? AND c.task_key=? AND c.kind='encoding_recovery_requested' "
            "AND NOT EXISTS (SELECT 1 FROM events r WHERE r.session_id=c.session_id AND r.task_key=c.task_key "
            "AND r.kind='encoding_recovery_result' AND r.event_id || ':claim'=c.event_id) LIMIT 2",
            (sid, key),
        ).fetchall()
        if not rows and not pending and not finishing:
            return None
        if len(rows) != 1 or not initial:
            raise ValueError("encoding_recovery_ambiguous_claim")
        lineage = json.loads(rows[0][1])
        scope = digest([self.namespace, sid, key])
        operation = "autonomy-reencode:" + scope + ":" + digest(lineage["recovery_id"])
        original = self.db.execute(
            "SELECT body FROM events WHERE event_id=? AND kind='slice_prepared' AND session_id=? AND task_key=?",
            ("autonomy-slice:" + scope, sid, key),
        ).fetchone()
        if (
            rows[0][0] != operation + ":claim"
            or not original
            or json.loads(original[0]) != initial
            or lineage.get("original_borrow_id") != initial.get("borrow_id")
            or lineage.get("attempt") != task.get("encoding_recovery_attempts")
            or (pending and (pending != operation or finishing or task["borrow_id"] != initial["borrow_id"]))
            or (finishing and (finishing["operation"] != operation or finishing["lineage"] != lineage))
        ):
            raise ValueError("encoding_recovery_claim_mismatch")
        return operation, lineage

    @staticmethod
    def _finish_binding(operation: str, lineage: dict, result: dict, task: dict) -> dict:
        return dict(
            operation=operation,
            lineage=lineage,
            borrow_id=result["payload"]["borrow_id"],
            result_sha256=digest(result),
            plan=[digest({k: v for k, v in step.items() if k not in {"state", "final_revision"}}) for step in task.get("fact_checks", [])],
        )

    def _saved_encoding(self, task: dict, operation: str, lineage: dict, *, cancelling: bool = False) -> dict | None:
        row = self.db.execute("SELECT state,payload_hash,result FROM stages WHERE id=?", (operation,)).fetchone()
        if not row:
            if task.get("encoding_recovery_pending"):
                return None
            raise ValueError("encoding_recovery_result_missing")
        if row[0] != "complete":
            if cancelling:
                return None
            raise RuntimeError("operation_unresolved_requires_reconciliation:" + operation)
        if row[1] != digest(cleaned({**lineage, **task["slice_request"]})):
            raise ValueError("encoding_recovery_request_mismatch")
        return json.loads(row[2])

    def cancellation_target(self, sid: str, key: str, task: dict) -> dict:
        """Close a committed replacement even when the owner lost the attach acknowledgement."""
        if not task.get("encoding_recovery_pending"):
            return task
        claim = self._open_recovery(sid, key, task)
        if not claim:
            raise ValueError("encoding_recovery_ambiguous_claim")
        result = self._saved_encoding(task, *claim, cancelling=True)
        if result is None:
            return task
        payload = result["payload"]
        bid = payload.get("borrow_id")
        if not bid or ("availability" in payload) != (bid == task["borrow_id"]):
            raise ValueError("encoding_recovery_invalid_borrow_receipt")
        # release_neutral checks this exact task, agent and unapplied borrow under lock.
        return {**task, "borrow_id": bid}

    def _resume_encoding(self, sid: str, key: str, session: dict, task: dict, operation: str, lineage: dict) -> dict:
        """Only reuse a complete retrieval. Never re-send an uncertain call on a read."""
        result = self._saved_encoding(task, operation, lineage)
        if result is None:
            return task["initial_unavailable"]
        if task.get("encoding_recovery_pending"):
            return self._attach_encoding(sid, key, session, operation, lineage, result)
        payload = result["payload"]
        if not payload.get("borrow_id") or task["borrow_id"] != payload["borrow_id"] or task["slice"].get("borrow_id") != task["borrow_id"]:
            raise ValueError("encoding_recovery_borrow_mismatch")
        if "availability" in payload:
            if task["borrow_id"] != lineage["original_borrow_id"] or task.get("encoding_recovery_finishing"):
                raise ValueError("encoding_recovery_invalid_borrow_receipt")
            return self._record_encoding_failure(sid, key, operation, lineage, payload)
        binding = self._finish_binding(operation, lineage, result, task)
        if task["borrow_id"] == lineage["original_borrow_id"] or task.get("encoding_recovery_finishing", binding) != binding:
            raise ValueError("encoding_recovery_binding_changed")
        if "encoding_recovery_finishing" not in task:
            # An earlier version committed the new borrow before writing the result.
            # Match the saved selection or an exact revision from this task's event chain.
            if task["slice"] != payload and not any(
                (event.get("payload", event) == task["slice"])
                for row in self.db.execute("SELECT body FROM events WHERE session_id=? AND task_key=? AND kind='slice_refreshed'", (sid, key))
                for event in [json.loads(row[0])]
            ):
                raise ValueError("encoding_recovery_revision_mismatch")
            task["encoding_recovery_finishing"] = binding
            self._save_task(sid, key, task, task["state"])
        return self._finish_encoding(sid, key, session, task, binding)

    def retry_encoding(self, session_id: str, task_key: str, recovery_id: str, *, limit: int) -> dict:
        """Restore the named operation or claim one explicit attempt after an encoding refusal."""
        _label(recovery_id, "recovery_id")
        if type(limit) is not int or limit < 0:
            raise ValueError("invalid_encoding_recovery_limit")
        session = self._session(session_id)
        scope = digest([self.namespace, session_id, task_key])
        operation = "autonomy-reencode:" + scope + ":" + digest(recovery_id)
        task = self._task(session_id, task_key)
        if task["state"] not in {"running", "recovery_required"}:
            raise ValueError("encoding_recovery_task_not_running")
        saved = self.db.execute(
            "SELECT body FROM events WHERE event_id=? AND kind='encoding_recovery_result' AND session_id=? AND task_key=?", (operation, session_id, task_key)
        ).fetchone()
        if saved:
            return self._replay_recovery(session_id, task_key, task, json.loads(saved[0]))
        opened = self._open_recovery(session_id, task_key, task)
        if opened:
            if opened[0] != operation:
                raise RuntimeError("encoding_recovery_pending_reconcile_original")
            if not task.get("encoding_recovery_pending"):
                return self._resume_encoding(session_id, task_key, session, task, *opened)
        with self._journal_transaction():
            task = self._task(session_id, task_key)
            row = self.db.execute("SELECT body FROM events WHERE event_id=? AND kind='slice_prepared'", ("autonomy-slice:" + scope,)).fetchone()
            initial = json.loads(row[0]) if row else {}
            failure = initial.get("availability", {})
            if (
                failure.get("reason") != "protocol_failure"
                or failure.get("stage") != "situation_encoding"
                or not initial.get("borrow_id")
                or task["borrow_id"] != initial["borrow_id"]
            ):
                raise ValueError("encoding_recovery_requires_initial_failure")
            pending = task.get("encoding_recovery_pending")
            if pending and pending != operation:
                raise RuntimeError("encoding_recovery_pending_reconcile_original")
            count = task.get("encoding_recovery_attempts", 0)
            attempt = count if pending else count + 1
            lineage = {"recovery_id": recovery_id, "original_borrow_id": initial["borrow_id"], "attempt": attempt}
            if not pending and count >= limit:
                denied = {**initial, "encoding_recovery": {**lineage, "attempt": count, "status": "budget_exhausted"}}
                self._event(operation, session_id, task_key, "encoding_recovery_result", denied)
                return denied
            if not pending:
                task.pop("encoding_recovery_result_id", None)
                task.update(
                    initial_unavailable=initial, encoding_recovery_started=True, encoding_recovery_pending=operation, encoding_recovery_attempts=attempt
                )
                self._save_task(session_id, task_key, task, task["state"])
                self._event(operation + ":claim", session_id, task_key, "encoding_recovery_requested", lineage)
        return self._retrieve_encoding(session_id, task_key, session, task, operation, lineage)

    def _retrieve_encoding(self, sid: str, key: str, session: dict, task: dict, operation: str, lineage: dict) -> dict:
        request = task["slice_request"]
        attempt_task = {
            **task,
            "encoding_recovery_operation": operation,
            "situation": self._trusted_situation(task["situation"], session_id=sid, task_key=key),
        }
        retrieve = getattr(self.backend, "retrieve", None)
        if not callable(retrieve):
            raise RuntimeError("encoding_recovery_requires_memory_backend")
        result = self._stage(operation, {**lineage, **request}, lambda: retrieve(session, attempt_task, request["budget"], request["query"]))
        return self._attach_encoding(sid, key, session, operation, lineage, result)

    def _record_encoding_failure(self, sid: str, key: str, operation: str, lineage: dict, payload: dict) -> dict:
        reply = {**payload, "encoding_recovery": {**lineage, "status": "protocol_failure"}}
        with self._journal_transaction():
            task = self._task(sid, key)
            if (
                task["state"] not in {"running", "recovery_required"}
                or task["borrow_id"] != lineage["original_borrow_id"]
                or self._open_recovery(sid, key, task) != (operation, lineage)
            ):
                raise ValueError("encoding_recovery_no_longer_current")
            task.pop("encoding_recovery_pending", None)
            task["encoding_recovery_result_id"] = operation
            self._event(operation, sid, key, "encoding_recovery_result", reply)
            self._save_task(sid, key, task, task["state"])
        return reply

    def _attach_encoding(self, sid: str, key: str, session: dict, operation: str, lineage: dict, result: dict) -> dict:
        payload = result["payload"]
        success = "availability" not in payload
        if not payload.get("borrow_id") or success == (payload["borrow_id"] == lineage["original_borrow_id"]):
            raise RuntimeError("encoding_recovery_invalid_borrow_receipt")
        if not success:
            return self._record_encoding_failure(sid, key, operation, lineage, payload)
        with self._journal_transaction():
            task = self._task(sid, key)
            if (
                task["state"] not in {"running", "recovery_required"}
                or task.get("encoding_recovery_pending") != operation
                or task["borrow_id"] != lineage["original_borrow_id"]
            ):
                raise ValueError("encoding_recovery_no_longer_current")
            task.pop("encoding_recovery_pending")
            task.update(situation=result["autonomy_context"], borrow_id=payload["borrow_id"], slice=payload)
            self._plan_fact_check(sid, key, task)
            task.pop("encoding_recovery_started", None)
            binding = self._finish_binding(operation, lineage, result, task)
            task["encoding_recovery_finishing"] = binding
            self._save_task(sid, key, task, task["state"])
        return self._finish_encoding(sid, key, session, task, binding)

    def _finish_encoding(self, sid: str, key: str, session: dict, task: dict, binding: dict) -> dict:
        check = getattr(self.backend, "check_delivery", None)
        if check:
            check(task)
        current = self._current_slice(sid, key, session, task)
        operation = binding["operation"]
        with self._journal_transaction():
            task = self._task(sid, key)
            if (
                task["state"] not in {"running", "recovery_required"}
                or task.get("encoding_recovery_finishing") != binding
                or task["borrow_id"] != current["borrow_id"]
            ):
                raise ValueError("encoding_recovery_no_longer_current")
            if check:
                check(task)
            reply = {**current, "encoding_recovery": {**binding["lineage"], "status": "recovered"}}
            self._event(operation, sid, key, "encoding_recovery_result", reply)
            task.pop("encoding_recovery_finishing")
            task["encoding_recovery_result_id"] = operation
            self._save_task(sid, key, task, task["state"])
        return reply

    def _replay_recovery(self, sid: str, key: str, task: dict, previous: dict) -> dict:
        recovery = previous.get("encoding_recovery", {})
        if recovery.get("status") != "recovered":
            return previous
        if task["state"] not in {"running", "recovery_required"} or task.get("borrow_id") != previous.get("borrow_id"):
            raise ValueError("encoding_recovery_no_longer_current")
        current = self.get_slice(sid, key)
        return {**current, "encoding_recovery": recovery}

    def clarify_address(self, session_id: str, task_key: str, *, clarification_id: str, choice_id: str) -> dict:
        """Select task intent among the addresses offered to this active borrow. No fact is attested."""
        if any(not is_sha256(value) for value in (clarification_id, choice_id)):
            raise ValueError("invalid_address_choice")
        with self.lock:
            task = self._task(session_id, task_key)
            if task["state"] not in {"running", "recovery_required"} or not task.get("slice"):
                raise ValueError("clarification_requires_active_slice")
            answer = {"clarification_id": clarification_id, "choice_id": choice_id}
            if task.get("intent_answer") == answer:
                return self.get_slice(session_id, task_key)
            prompt = task["slice"].get("clarification")
            if not prompt or prompt["clarification_id"] != clarification_id:
                raise ValueError("clarification_not_current")
            if choice_id != prompt.get("decline_choice_id") and not any(c["choice_id"] == choice_id for c in prompt["choices"]):
                raise ValueError("address_choice_not_offered")
            situation = {**task["situation"], "selected_address": choice_id}
            if prompt.get("route_id"):
                situation["route_choices"] = {**situation.get("route_choices", {}), prompt["route_id"]: choice_id}
            event_id = "address-choice:" + digest([self.namespace, session_id, task_key, clarification_id])
            selected = self._refresh(session_id, task_key, event_id, situation, intent_answer=answer)
            if choice_id == prompt.get("decline_choice_id"):
                return selected
            grounded = self._ground_task_facts(session_id, task_key, self._session(session_id))
            return selected if grounded is None else grounded

    def follow_up(self, session_id: str, task_key: str, *, observation_event_id: str, query: str) -> dict:
        """Refine the active borrow after a host observation; the question supplies search text only."""
        _label(observation_event_id, "observation_event_id")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("follow_up_query_required")
        query = cleaned(query)
        with self.lock:
            task = self._task(session_id, task_key)
            if task.get("pending_observation"):
                raise ValueError("observation_refresh_incomplete")
            if task["state"] not in {"running", "recovery_required"} or not task.get("slice"):
                raise ValueError("follow_up_requires_active_slice")
            source = self.db.execute(
                "SELECT seq,chain,body FROM events WHERE event_id=? AND session_id=? AND task_key=? "
                "AND kind='host_observation' AND seq>(SELECT MIN(seq) FROM events "
                "WHERE session_id=? AND task_key=? AND kind='slice_prepared')",
                (observation_event_id, session_id, task_key, session_id, task_key),
            ).fetchone()
            if source is None:
                raise ValueError("follow_up_requires_observed_tool_result")
            observation = json.loads(source["body"])
            kind = observation.get("event")
            if kind not in {"tool_result", "observation_source"}:
                raise ValueError("follow_up_requires_observed_tool_result")
            if kind == "observation_source" or observation.get("effect") != "read_only":
                # These paths update or invalidate facts before a borrow may be reselected.
                applied = self.db.execute(
                    "SELECT 1 FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='slice_refreshed'",
                    (observation_event_id + ":refresh", session_id, task_key),
                ).fetchone()
                if not applied:
                    raise ValueError("observation_refresh_incomplete")
            follow_up = {"event_id": observation_event_id, "kind": kind, "seq": source["seq"], "sha256": source["chain"], "query": query}
            previous = task.get("follow_up")
            if previous and previous["seq"] >= source["seq"]:
                if previous != follow_up:
                    raise ValueError("follow_up_observation_superseded_or_query_changed")
                return self.get_slice(session_id, task_key)
            event_id = "follow-up:" + digest([self.namespace, session_id, task_key, observation_event_id])
            return self._refresh(session_id, task_key, event_id, task["situation"], follow_up=follow_up)

    def record_delivery(
        self, session_id: str, task_key: str, event_id: str, payload: str | dict, level: str = "host_context_accepted", *, request: dict | None = None
    ) -> dict:
        """Record host acceptance of a memory payload at the stated delivery level and return its receipt."""
        task = self._task(session_id, task_key)
        if task.get("pending_observation"):
            raise ValueError("observation_refresh_incomplete")
        if level not in DELIVERY_LEVELS:
            raise ValueError("invalid_delivery_level")
        if level == "model_request_observed":
            raise PermissionError("actual_request_requires_host_capture")
        if isinstance(payload, dict) and payload.get("borrow_id") != task.get("borrow_id") and task.get("initial_unavailable"):
            initial = task["initial_unavailable"]
            historical = initial
            lineage = payload.get("encoding_recovery", {})
            if isinstance(lineage, dict) and lineage.get("recovery_id"):
                op = "autonomy-reencode:" + digest([self.namespace, session_id, task_key]) + ":" + digest(lineage["recovery_id"])
                event = self.db.execute("SELECT body FROM events WHERE event_id=? AND kind='encoding_recovery_result'", (op,)).fetchone()
                historical = json.loads(event[0]) if event else {}
            visible = {k: v for k, v in historical.items() if k != "selection_trace"}
            if (
                not historical.get("availability")
                or historical.get("artifacts") != []
                or historical.get("borrow_id") != initial["borrow_id"]
                or payload not in (visible, historical)
            ):
                raise ValueError("historical_unavailable_receipt_mismatch")
            task = {**task, "borrow_id": initial["borrow_id"], "slice": historical}
        if not task.get("borrow_id") or not self._memory_fragment_valid(task, payload if isinstance(payload, str) else canonical(payload)):
            raise ValueError("prepared_payload_not_bound_to_memory_slice")
        return self._event(
            event_id,
            session_id,
            task_key,
            "delivery",
            {
                "level": level,
                "payload_sha256": digest(payload),
                "borrow_id": task["borrow_id"],
                "claim_only": level == "host_context_accepted",
                "materials": self._slice_manifest(task),
                "revision": task["slice"].get("revision", 0),
            },
        )

    def finish_task(
        self,
        session_id: str,
        task_key: str,
        event_id: str,
        outcome: str,
        journal: str,
        experience_candidates: list[str] | None = None,
        application_reports: list[dict] | None = None,
        evidence: object = None,
        stage_only: bool = True,
        result: str = "",
        mismatch: str = "",
        publish: bool | None = None,
    ) -> dict:
        """Record the worker's outcome and stage its experience. Publishing requires learning permission and a separate admission step."""
        session, task = self._session(session_id), self._task(session_id, task_key)
        if task["state"] == "interrupted":
            raise ValueError("task_interrupted")
        outcome = TaskOutcome.parse(outcome).value
        candidates = [] if experience_candidates is None else experience_candidates
        from ..core.worker_report import too_many

        if (
            not isinstance(candidates, list)
            or too_many(candidates)
            or any(not isinstance(x, str) or len(x) > 1000000 for x in candidates)
            or sum(map(len, candidates)) > 2000000
        ):
            raise ValueError("experience_requires_0_to_5_texts_max_1m_each_2m_total")
        report = cleaned(
            {
                "outcome": outcome,
                "journal": journal,
                "experience_candidates": candidates,
                "application_reports": [] if application_reports is None else application_reports,
                "evidence": evidence,
                "result": result or outcome,
                "mismatch": mismatch,
                "outcome_verification": "unverified_claim",
            }
        )
        if task.get("report") and task["report"] != report:
            raise ValueError("task_result_already_recorded")
        if not task.get("report") and report["application_reports"] != []:
            from ..experience.practice import validate_reports

            # Earlier full versions in this borrow remain reportable after refresh.
            issued = {}
            for event in self.db.execute(
                "SELECT body FROM events WHERE session_id=? AND task_key=? AND kind IN ('slice_prepared','slice_refreshed','encoding_recovery_result') ORDER BY seq",
                (session_id, task_key),
            ):
                body = json.loads(event[0])
                packet = body.get("payload", body)
                if packet.get("borrow_id") == task.get("borrow_id"):
                    for card in packet.get("artifacts", []):
                        issued[card["id"]] = card
            validate_reports(report["application_reports"], list(issued.values()), captured=self._practice_journal(session_id, task_key))
        receipt, state = self.journal.stage_report(session_id, task_key, event_id, report, learning=session["learning"], append=self._event, publish=publish)
        if state == "published":
            return {"task_result": receipt, "learning": state}
        if not stage_only and session["learning"]:
            return {"task_result": receipt, "learning": self.publish_experience(session_id, task_key)}
        return {"task_result": receipt, "learning": state, "outcome_verification": "unverified_worker_report"}

    def _practice_journal(self, session_id: str, task_key: str) -> list[dict]:
        events = self.db.execute(
            "SELECT kind,chain,body FROM events WHERE session_id=? AND task_key=? AND kind IN ('host_observation','fact_projection') ORDER BY seq",
            (session_id, task_key),
        )
        entries, projections = [], []
        for kind, chain, raw in events:
            body = json.loads(raw)
            if kind == "host_observation" and body.get("event") == "tool_result" and body.get("output") is not None:
                entries.append(body)
            if kind == "fact_projection":
                projections.append({"projection": json.loads(self._projection_excerpt(body["fact"], body["value"], chain))})
        # Keep historical journal:N positions for captured tool results.
        entries.extend(projections)
        return entries

    def publish_experience(self, session_id: str, task_key: str) -> dict:
        """Publish staged experience through the owner backend and return its saved result on replay."""
        session, task = self._session(session_id), self._task(session_id, task_key)
        if not session["learning"]:
            raise PermissionError("session_learning_disabled")
        if task["state"] == "interrupted":
            raise ValueError("task_interrupted")
        if not task.get("report") or not task.get("borrow_id"):
            raise ValueError("task_result_and_borrow_required")
        entries = self._practice_journal(session_id, task_key)
        if entries:
            self._task_backend().seal_evidence(task, entries)
        oid = "autonomy-publish:" + digest([self.namespace, session_id, task_key])

        def check_publication() -> None:
            if self._task(session_id, task_key)["state"] == "interrupted":
                raise ValueError("task_interrupted")
            check = getattr(self.backend, "check_publication", None)
            if check and not task.get("publication"):
                check(task)

        result = self._stage(oid, task["report"], lambda: self._task_backend().publish(session, task, task["report"], oid), before_claim=check_publication)
        self.journal.commit_publication(session_id, task_key, oid, result, append=self._event)
        return result
