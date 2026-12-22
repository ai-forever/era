"""Signed host events, projections of observations and refreshed memory slices."""

from __future__ import annotations

import json
import time
from typing import Protocol, runtime_checkable

from ..foundation.autonomy_journal import canonical, cleaned, digest
from .autonomy_core import AutonomyCore, POLICY
from .host_signing import receipt_signature, verify_host_event
from ..foundation.runtime_io import is_sha256
from ..foundation.task_fact_protocol import BATCH_FIELDS, ACTION_CONFIRMATIONS
from ..foundation.semantic_protocol import SCHEMA, DECLARED_DICTIONARY
from ..core.task_facts import missing_facts
from ..core.batch_policy import SERIALS, STATUS, BATCH_KEYS, current_serial


@runtime_checkable
class _RefreshBackend(Protocol):
    def refresh(self, session: dict, task: dict, situation: dict, operation_id: str, observation_receipt: dict) -> dict: ...


class AutonomyHostEvents(AutonomyCore):
    """Accepts owner-signed host observations and keeps the delivered slice current."""

    @staticmethod
    def _projection_excerpt(fact: str, value: object, chain: str) -> str:
        return canonical({"fact": fact, "projection_sha256": chain, "value": value})

    def _reporting_slice(self, sid: str, key: str, task: dict) -> dict:
        templates = self.application_templates(sid, key, task)
        response = {**task["slice"], "application_templates": templates} if templates else task["slice"]
        restriction = task.get("situation", {}).get("batch_restriction")
        if restriction:
            response = {
                **response,
                "task_fact_verification": {"status": "unconfirmed", "reason": restriction, "confirm": ["batch.status"], "automatic_retry": False},
            }
        return response

    def application_templates(self, session_id: str, task_key: str, task: dict | None = None) -> list[dict]:
        """Drafts for full currently delivered cards. A template does not attest use."""
        from ..experience.beacon import evaluate_condition, identified_preconditions

        task = self._task(session_id, task_key) if task is None else task
        situation = task.get("situation") or {}
        drafts = []
        for card in (task.get("slice") or {}).get("artifacts", []):
            contract = card.get("beacon") or {}
            if not card.get("content_sha256") or not contract.get("post"):
                continue
            draft = {
                "artifact_id": card["id"],
                "version": card["version"],
                "content_sha256": card["content_sha256"],
                "applied": True,
                "pre_observations": [],
                "post_observations": [],
                "evidence": [],
                "mismatch_step": "",
                "cause": "none",
            }
            for phase in ("pre", "post"):
                conditions = contract.get(phase, [])
                for condition in identified_preconditions(conditions) if phase == "pre" else conditions:
                    fact = condition["fact"]
                    entry = {"condition_id": condition.get("id") or fact, "status": "unknown", "evidence": []}
                    value = situation.get("facts", {}).get(fact)
                    proof = situation.get("fact_evidence", {}).get(fact)
                    if phase == "pre" and self._verify_fact(fact, value, proof, session_id=session_id, task_key=task_key):
                        result = evaluate_condition(condition, {fact: value})["state"]
                        excerpt = self._projection_excerpt(fact, value, proof["receipt"]["sha256"])
                        if result in ("true", "false") and len(excerpt) <= 4000:
                            entry.update(status="met" if result == "true" else "not_met", evidence=[{"ref": "journal", "excerpt": excerpt}])
                    draft[phase + "_observations"].append(entry)
            drafts.append(draft)
        return drafts

    def observe(self, session_id: str, task_key: str, event_id: str, observation: object, trusted: bool = False) -> dict:
        """Record an unverified worker claim for an active session and task. Reusing an event ID requires the same claim."""
        with self._journal_transaction():
            self._task(session_id, task_key)
            if trusted:
                raise PermissionError("trusted_observation_requires_signed_host_event")
            return self._event(event_id, session_id, task_key, "worker_claim", {"observation": observation, "verified": False})

    def accept_host_event(self, signed: dict) -> dict:
        """Owner/host channel only. The signing key is never returned by MCP."""
        with self.lock:
            receipt = self._accept_host_event(signed)
            if isinstance(receipt, dict) and receipt.get("event_id"):
                proof = receipt_signature(self.root / "host.key", signed["body"], receipt)
                return {**receipt, "receipt_signature": proof}
            return receipt

    def _accept_host_event(self, signed: dict) -> dict:
        body = verify_host_event(self.root, signed)
        if body.get("namespace") != self.namespace:
            raise PermissionError("host_namespace_mismatch")
        session_id, task_key = body["session_id"], body.get("task_key", "")
        observation = body["observation"]
        if isinstance(observation, dict) and observation.get("event") == "activation":
            args = dict(observation["activation"])
            if args.get("session_id") != session_id:
                raise PermissionError("activation_session_binding_mismatch")
            return self.activate(**args)
        self._session(session_id)
        if task_key:
            self._task(session_id, task_key)
        if not isinstance(observation, dict):
            raise ValueError("host_observation_must_be_object")
        event = observation.get("event")
        if event == "host_steps_v1":
            from ..experience import host_steps

            # This path is reached only after the owner's host signature and namespace check.
            # No worker claim, report, MCP input field or task goal populates these rows.
            with self._journal_transaction():
                task = self._task(session_id, task_key)
                # Owners reopen between issuing the request and receiving the signed
                # capture. Recovered deliveries require the same live borrow.
                if task["state"] not in {"running", "recovery_required"} or not task.get("slice") or task.get("report") or task.get("pending_observation"):
                    raise ValueError("host_steps_require_running_task")
                check = getattr(self.backend, "check_delivery", None)
                if check:
                    check(task)
                summary = host_steps.checked(task, observation)
                if event in task and task[event] != summary:
                    raise ValueError("host_steps_already_bound")
                receipt = self._event(body["event_id"], session_id, task_key, "host_observation", summary)
                if not receipt["replayed"]:
                    self._save_task(session_id, task_key, {**task, event: summary}, task["state"])
                return receipt
        if event == "model_request_witness":
            task = self._task(session_id, task_key)
            evidence = observation.get("context_sha256")
            deliveries = [
                json.loads(r[0])
                for r in self.db.execute("SELECT body FROM events WHERE session_id=? AND task_key=? AND kind='delivery'", (session_id, task_key))
            ]
            matching = next((row for row in deliveries if row.get("payload_sha256") == evidence), None)
            if not observation.get("exact_fragment_found") or not matching or not is_sha256(observation.get("request_sha256")):
                raise ValueError("request_witness_not_bound_to_prepared_context")
            observation = {
                **observation,
                "level": "model_request_observed",
                "borrow_id": task["borrow_id"],
                "materials": matching.get("materials", []),
                "revision": matching.get("revision", 0),
            }
        if event == "model_request":
            task = self._task(session_id, task_key)
            fragment = observation.get("memory_text")
            request = observation.get("request")
            if not isinstance(fragment, str) or not fragment or not isinstance(request, dict):
                raise ValueError("actual_request_capture_missing")
            if not self._memory_fragment_valid(task, fragment):
                raise ValueError("observed_fragment_not_bound_to_memory_slice")
            # A nonempty exact fragment must appear in a message, not metadata.
            messages = request.get("messages", [])
            contents = [m.get("content") for m in messages if isinstance(m, dict)]
            texts = [c for c in contents if isinstance(c, str)] + [b.get("text", "") for c in contents if isinstance(c, list) for b in c if isinstance(b, dict)]
            if not any(fragment in t for t in texts):
                raise ValueError("memory_not_in_observed_request")
            observation = {
                "event": "model_request",
                "level": "model_request_observed",
                "borrow_id": task["borrow_id"],
                "memory_text_sha256": digest(fragment),
                "request_sha256": digest(request),
                "materials": self._slice_manifest(task),
                "revision": task["slice"].get("revision", 0),
            }
        if task_key and event == "interrupted":
            with self._journal_transaction():
                self._interrupt_task(session_id, task_key)
                receipt = self._event(body["event_id"], session_id, task_key, "host_observation", observation)
            return {**receipt, "task_state": self._task(session_id, task_key)["state"], "task_success": None}
        if task_key and event in {"observation_source", "tool_result"}:
            return self._observe_task(session_id, task_key, body)
        return self._event(body["event_id"], session_id, task_key, "host_observation", observation)

    @staticmethod
    def _fact_version(task: dict) -> str:
        situation = task["situation"]
        return digest([task["borrow_id"], situation.get("facts"), situation.get("fact_evidence"), task.get("fact_observed_through")])

    def _legacy_change(self, task: dict, receipt: dict, observation: dict) -> bool:
        """A previous release could persist a changed fact before attempting reselection."""
        event_id = receipt["event_id"]
        if not task.get("borrow_id") or self.db.execute("SELECT 1 FROM events WHERE event_id=?", (event_id + ":refresh",)).fetchone():
            return False
        through = task.get("fact_observed_through", {})
        if observation["event"] == "observation_source":
            projection = receipt.get("projection")
            return bool(
                projection and projection["source_receipt"]["sha256"] == receipt["sha256"] and through.get(projection["fact"]) == projection["observed_at"]
            )
        if observation.get("effect") == "read_only":
            return False
        created = self.db.execute("SELECT created FROM events WHERE event_id=?", (event_id,)).required_row()[0]
        affected = observation.get("affected_facts")
        return any(ts == created and (affected is None or fact in affected) for fact, ts in through.items())

    def _observe_task(self, session_id: str, task_key: str, body: dict) -> dict:
        """Commit the signed event, its fact change and withdrawal of the active slice together."""
        event_id, observation = body["event_id"], body["observation"]
        with self._journal_transaction():
            task = self._task(session_id, task_key)
            pending = task.get("pending_observation")
            if pending and pending.get("event_id") != event_id:
                raise ValueError("observation_refresh_incomplete")
            if task["state"] != "running" and not (task["state"] == "recovery_required" and pending):
                raise ValueError("observation_requires_running_task")
            check = getattr(self.backend, "check_delivery", None)
            if check:
                check(task)
            receipt = self._event(event_id, session_id, task_key, "host_observation", observation)
            if receipt["replayed"]:
                # Never re-project an old observation over a later one, even for a write.
                if observation["event"] == "observation_source":
                    prior = self.db.execute(
                        "SELECT body FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='fact_projection'",
                        (event_id + ":projection", session_id, task_key),
                    ).fetchone()
                    receipt["projection"] = json.loads(prior[0]) if prior else None
                if not pending and not self._legacy_change(task, receipt, observation):
                    return receipt
                if pending and pending != {"event_id": event_id, "sha256": receipt["sha256"], "version": self._fact_version(task)}:
                    raise ValueError("observation_refresh_identity_mismatch")
            else:
                if pending:
                    raise ValueError("observation_refresh_identity_mismatch")
                if observation["event"] == "tool_result" and observation.get("effect") == "read_only":
                    return receipt
                receipt = self._apply_observation(session_id, task_key, body, task, receipt)
                if receipt.get("applied") is False:
                    return receipt
            if not pending:
                if task.get("borrow_id"):
                    task["pending_observation"] = {"event_id": event_id, "sha256": receipt["sha256"], "version": self._fact_version(task)}
                    # The immutable journal and borrow history retain the old receipt.
                    # Never leave the old body visible through an open_task replay.
                    task["slice"] = {"borrow_id": task["borrow_id"], "artifacts": []}
                self._save_task(session_id, task_key, task, task["state"])
        if task.get("borrow_id"):
            # This refresh is strictly local. A crash rolls back the journal stage,
            # while the core can replay a committed revision by the same operation ID.
            with self._journal_transaction():
                refreshed = self.refresh(session_id, task_key, event_id + ":refresh", task["situation"])
                if observation["event"] == "tool_result":
                    receipt["refresh"] = {"borrow_id": task["borrow_id"], "revision": refreshed.get("revision"), "delivery_required": True}
        return receipt

    @staticmethod
    def _replace_batch(task: dict, key: str, value: object, observed: float) -> None:
        # Never reuse an earlier object's lifecycle or action approval on a new owner.
        facts = task["situation"].get("facts", {})
        if key == STATUS:
            invalidate = ACTION_CONFIRMATIONS
        elif key in SERIALS and current_serial(facts) != str(value):
            invalidate = BATCH_KEYS - {key}
        else:
            return
        proofs = task["situation"].get("fact_evidence", {})
        for name in invalidate:
            if name in facts:
                facts[name] = None
                proofs.pop(name, None)
                watermarks = task.setdefault("fact_observed_through", {})
                watermarks[name] = max(observed, watermarks.get(name, observed))

    def _apply_observation(self, session_id: str, task_key: str, body: dict, task: dict, receipt: dict) -> dict:
        observation = body["observation"]
        if observation["event"] == "observation_source":
            # Owner-curated bindings determine meaning; a host or model cannot
            # supply an arbitrary fact/value pair and call it observed.
            bindings_path = self.root / "observation-bindings.json"
            bindings = json.loads(bindings_path.read_text("utf-8")) if bindings_path.exists() else {}
            approved = bindings.get(observation.get("binding_id"))
            if not approved or approved.get("tool_name") != observation.get("tool_name"):
                raise PermissionError("observation_binding_not_approved")
            from ..experience.observation import project, validate_binding

            binding = validate_binding(approved["binding"])
            if "source" in observation and digest(observation["source"]) != digest(binding["source"]):
                raise PermissionError("observation_source_mismatch")
            value = project(binding, observation.get("source_value"))
            now = time.time()
            observed = observation.get("observed_at", now)
            if type(observed) not in (float, int) or not now - 60 <= observed <= now:
                raise ValueError("observation_time_outside_capture_window")
            fact = binding["fact"]
            # One chronology for aliases of the current object. A delayed
            # approval cannot cross a later status or switch of identity.
            linked = SERIALS | {STATUS} if fact in BATCH_KEYS else frozenset()
            through = task.get("fact_observed_through", {})
            proofs = task["situation"].get("fact_evidence", {})
            stamps = [through[k] for k in linked | {fact} if k in through]
            stamps.extend(proofs[k]["observed_at"] for k in linked | {fact} if k in proofs)
            cursor = max(stamps, default=None)
            if cursor is not None and observed <= cursor:
                # Keep the signed input in the journal. Only the first accepted
                # observation at a timestamp can project a value into a task.
                return {**receipt, "projection": None, "applied": False, "reason": "observation_not_newer"}
            projection = {
                "fact": binding["fact"],
                "value": value,
                "observed_at": observed,
                "expires_at": observed + binding["ttl_seconds"],
                "source_receipt": receipt,
                "binding_sha256": digest(approved),
                "binding_id": observation["binding_id"],
            }
            if fact == STATUS or fact in ACTION_CONFIRMATIONS:
                # The signer attests the state of this task's current object.
                # A detached status or approval cannot be reused on a later ID.
                current = self._trusted_situation(task["situation"], session_id=session_id, task_key=task_key)
                serial = current_serial(current.get("facts", {}))
                if serial is None:
                    return {**receipt, "projection": None, "applied": False, "reason": "batch_identity_required"}
                projection["batch_owner"] = serial
                if fact in ACTION_CONFIRMATIONS:
                    state = current.get("fact_evidence", {}).get(STATUS, {})
                    required = "active" if fact == "shipment.approved_serial" else "cancelled"
                    if current.get("batch_restriction") or type(value) is not str or value != serial or current["facts"].get(STATUS) != required or not state:
                        return {**receipt, "projection": None, "applied": False, "reason": "current_batch_status_required"}
                    projection["batch_status_receipt"] = state["receipt"]["sha256"]
            proof_receipt = self._event(body["event_id"] + ":projection", session_id, task_key, "fact_projection", projection)
            proof = {
                "receipt": {"namespace": self.namespace, "event_id": proof_receipt["event_id"], "sha256": proof_receipt["sha256"]},
                "observed_at": observed,
                "expires_at": projection["expires_at"],
                "adapter_policy": POLICY,
            }
            self._replace_batch(task, fact, value, observed)
            task.setdefault("fact_observed_through", {})[fact] = observed
            task["situation"].setdefault("facts", {})[binding["fact"]] = value
            task["situation"].setdefault("fact_evidence", {})[binding["fact"]] = proof
            return {**receipt, "projection": projection, "fact_evidence": proof}
        affected = observation.get("affected_facts")
        if affected is not None and (not isinstance(affected, list) or not all(isinstance(item, str) and item for item in affected)):
            raise ValueError("invalid_affected_facts")
        if affected and set(affected).intersection(BATCH_FIELDS - {"batch.status"}):
            affected = sorted(set(affected) | BATCH_FIELDS | ACTION_CONFIRMATIONS)
        elif affected and STATUS in affected:
            affected = sorted(set(affected) | ACTION_CONFIRMATIONS)
        invalidated_at = self.db.execute("SELECT created FROM events WHERE event_id=?", (receipt["event_id"],)).required_row()[0]
        for fact in list(task["situation"].get("facts", {})):
            if affected is None or fact in affected:
                watermarks = task.setdefault("fact_observed_through", {})
                if fact in watermarks and watermarks[fact] > invalidated_at:
                    continue
                watermarks[fact] = invalidated_at
                task["situation"]["facts"][fact] = None
                task["situation"].get("fact_evidence", {}).pop(fact, None)
        return receipt

    def refresh(self, session_id: str, task_key: str, event_id: str, situation: dict) -> dict:
        """Refresh delivery using the task situation and the exact host observation receipt."""
        return self._refresh(session_id, task_key, event_id, situation)

    def _plan_fact_check(self, session_id: str, task_key: str, task: dict, route: str = "") -> None:
        """Persist the work with its selection. A negative reading also consumes its field."""
        selected = task["slice"]
        if not getattr(self, "task_text_facts", True) or not callable(getattr(self.backend, "ground_task_facts", None)) or selected.get("availability"):
            return
        blocked = missing_facts(selected.get("selection_trace"))
        if not blocked:
            return
        checks = task.setdefault("fact_checks", [])
        # A field names a single typed task parameter, including its subject.
        # Never renew its TTL or re-ask a negative reading via a different card.
        covered = {field for step in checks for fields in step["blocked"].values() for field in fields}
        covered.update(task.get("fact_observed_through", {}))
        blocked = {card: sorted(set(fields) - covered) for card, fields in blocked.items() if set(fields) - covered}
        if not blocked:
            return
        # The wire contract has a root and at most eight subquestions.
        if len(checks) >= 9:
            task["fact_check_limit"] = True
            return
        base = "autonomy-facts:" + digest([self.namespace, session_id, task_key])
        plan = dict(
            task_id=task["task_id"],
            task_sha256=digest(task["envelope"]["text"]),
            borrow_id=task["borrow_id"],
            revision=selected.get("revision"),
            route=route,
            answer=task.get("intent_answer"),
            blocked=blocked,
            schema=SCHEMA,
            dictionary=DECLARED_DICTIONARY,
        )
        operation = base if not checks else base + ":" + digest(plan)
        checks.append({**plan, "operation": operation, "state": "pending"})

    def _refresh(
        self,
        session_id: str,
        task_key: str,
        event_id: str,
        situation: dict,
        *,
        follow_up: dict | None = None,
        intent_answer: dict[str, str] | None = None,
    ) -> dict:
        session, task = self._session(session_id), self._task(session_id, task_key)
        if not task.get("borrow_id"):
            raise ValueError("borrow_required_for_refresh")
        pending = task.get("pending_observation")
        if pending and (event_id != pending["event_id"] + ":refresh" or situation != task["situation"] or pending["version"] != self._fact_version(task)):
            raise ValueError("observation_refresh_incomplete")
        previous = task["situation"]
        step = (task.get("fact_checks") or [{}])[-1]
        finishing = step.get("state") in {"pending", "projected"}
        if finishing and (step["state"] != "projected" or event_id != step["operation"] + ":refresh" or situation != previous):
            raise ValueError("fact_verification_incomplete_resume_query")
        prompt = task["slice"].get("clarification") or {}
        if not intent_answer and any(situation.get(k) != previous.get(k) for k in ("selected_address", "route_choices")):
            raise ValueError("address_choice_requires_offered_clarification")
        if any(previous.get(key) and situation.get(key) != previous[key] for key in ("goal", "relation", "subquestions", "source_conflicts")):
            raise ValueError("observation_refresh_cannot_change_task_address")
        situation = {
            **situation,
            "constraints": sorted(set(previous.get("constraints", [])) | set(situation.get("constraints", []))),
            "capabilities": previous.get("capabilities", []),
        }
        situation = self._trusted_situation(situation, session_id=session_id, task_key=task_key)
        receipt = {"schema": POLICY, "event_id": event_id, "trusted_projection": True}
        if intent_answer is not None:
            task["intent_answer"] = intent_answer
            receipt.update(intent_answer=intent_answer, trusted_projection=False)
        if follow_up is not None:
            task["follow_up"] = follow_up
            receipt["host_event_id"] = follow_up["event_id"]
            receipt["host_event_sha256"] = follow_up["sha256"]
            receipt["trusted_projection"] = follow_up["kind"] == "observation_source"
        arguments = {"situation": situation, "follow_up": task["follow_up"]} if task.get("follow_up") else situation
        operation_id = "autonomy-refresh:" + digest(event_id)
        verify_lease = getattr(self.backend, "check_delivery", None)
        if verify_lease:
            verify_lease(task)

        def bind_refresh() -> None:
            if self.db.execute("SELECT 1 FROM stages WHERE id=?", (operation_id,)).fetchone():
                return
            self._event(
                "refresh-intent:" + operation_id,
                session_id,
                task_key,
                "refresh_intent",
                {"operation": operation_id, "borrow_id": task["borrow_id"], "payload_hash": digest(cleaned(arguments))},
            )

        backend = self.backend
        if not isinstance(backend, _RefreshBackend):
            raise ValueError("refresh_backend_required")
        result = self._stage(operation_id, arguments, lambda: backend.refresh(session, task, situation, operation_id, receipt), before_claim=bind_refresh)
        if verify_lease:
            verify_lease(task)
        with self._journal_transaction():
            task["situation"] = situation
            task["slice"] = result.get("payload", result)
            if finishing:
                step.update(state="complete", final_revision=task["slice"].get("revision"))
            if intent_answer is not None and intent_answer["choice_id"] != prompt.get("decline_choice_id"):
                self._plan_fact_check(session_id, task_key, task, prompt.get("route_id", ""))
            if pending:
                task.pop("pending_observation")
                task["state"] = "running"
            self._save_task(session_id, task_key, task, task["state"])
            self._event(event_id, session_id, task_key, "slice_refreshed", result)
        return self._reporting_slice(session_id, task_key, task)

    @staticmethod
    def _slice_manifest(task: dict) -> list[dict]:
        return [
            {"id": item.get("id"), "version": item.get("version"), "body_sha256": digest(item.get("body", "")), "source_section": item.get("source_section")}
            for item in task.get("slice", {}).get("artifacts", [])
        ]

    @staticmethod
    def _memory_fragment_valid(task: dict, fragment: str) -> bool:
        artifacts = task.get("slice", {}).get("artifacts", [])
        if not artifacts:
            return bool(task.get("borrow_id") and task["borrow_id"] in fragment)
        return all(
            isinstance(item.get("body"), str) and item["body"] and (item["body"] in fragment or json.dumps(item["body"], ensure_ascii=False)[1:-1] in fragment)
            for item in artifacts
        )
