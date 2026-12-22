"""Journal core of the session service: staging, activation, fact trust and lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

from ..foundation.autonomy_journal import canonical, cleaned, digest, _label
from ..foundation.operation_metrics import stage as metric_stage
from ..foundation.task_fact_protocol import ACTION_CONFIRMATIONS, BATCH_FIELDS
from ..core import semantic_decision, batch_policy
from ..core.situation_fragments import TaskFragments
from ..core.task_facts import TASK_TEXT_POLICY
from ..storage.session_journal import SessionJournal
from .autonomy_backend import CoreBackend, LocalRefreshRejected
from .query_backends import JournalOnlyBackend

POLICY = batch_policy.HOST_OBSERVATION_POLICY
DELIVERY_LEVELS = {"prepared", "host_context_accepted", "model_request_observed"}
REQUIRED_HOOKS = {"session", "context", "tool_result", "interrupt", "resume"}
PROCESS_OWNER = str(os.getpid()) + ":" + uuid.uuid4().hex


class AutonomyCore:
    """Durable journal, idempotent stages, session activation and the trust boundary for facts."""

    def __init__(self, root: str | Path, namespace: str, backend: CoreBackend | JournalOnlyBackend | None = None) -> None:
        self.namespace = _label(namespace, "namespace")
        self.root = Path(root).expanduser().resolve() / hashlib.sha256(namespace.encode()).hexdigest()[:24]
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "session-journal"
        self.backend = backend or CoreBackend()
        self.journal = SessionJournal(self.path)
        self.lock, self.db = self.journal.lock, self.journal.db
        try:
            # Subclasses must reject incompatible journals before any schema,
            # process-owner recovery, or backend mutation on this connection.
            self._validate_journal_compatibility()
            self._initialize_journal_schema()
            # Namespaced physical DB is the P0 isolation boundary, not a project tag.
            self.backend.bind_namespace(namespace)
            self.verify_journal()
            with self._journal_transaction():
                previous_owner = self.db.execute("SELECT value FROM journal_meta WHERE key='process_owner'").fetchone()
                if previous_owner and previous_owner[0] != PROCESS_OWNER:
                    self.db.execute("UPDATE stages SET state='unknown',error='owner_process_interrupted' WHERE state='inflight' AND owner!=?", (PROCESS_OWNER,))
                    self.db.execute("UPDATE tasks SET state='recovery_required' WHERE state='running'")
                self.db.execute("INSERT INTO journal_meta VALUES('process_owner',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (PROCESS_OWNER,))
        except BaseException:
            self.db.close()
            raise

    def _initialize_journal_schema(self) -> None:
        self.journal.initialize_schema(self._validate_journal_compatibility)

    def _validate_journal_compatibility(self) -> None:
        self.journal.check_compatibility()

    def close(self) -> None:
        """Close the journal connection after pending callers have stopped using this service."""
        self.db.close()

    def _bound_refresh(self, session_id: str, task_key: str, task: dict, operation_id: str, payload_hash: str) -> bool:
        """Bind an interrupted local refresh, including older observation-based follow-ups."""
        intent = self.db.execute(
            "SELECT body FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='refresh_intent'",
            ("refresh-intent:" + operation_id, session_id, task_key),
        ).fetchone()
        if intent:
            return json.loads(intent[0]) == {"operation": operation_id, "borrow_id": task["borrow_id"], "payload_hash": payload_hash}
        for event in self.db.execute("SELECT event_id,body FROM events WHERE session_id=? AND task_key=? AND kind='host_observation'", (session_id, task_key)):
            if json.loads(event[1]).get("event") not in {"observation_source", "tool_result"}:
                continue
            follow_up = "follow-up:" + digest([self.namespace, session_id, task_key, event[0]])
            if operation_id in {"autonomy-refresh:" + digest(follow_up), "autonomy-refresh:" + digest(event[0] + ":refresh")}:
                return True
        return False

    def reconcile(self, session_id: str, task_key: str = "") -> dict:
        """Inspect unresolved operations and recover results supported by durable core receipts."""
        self._session(session_id)
        allowed = set()
        if task_key:
            key = digest([self.namespace, session_id, task_key])
            allowed.update({"autonomy-begin:" + key, "autonomy-publish:" + key})
        for task in self.db.execute("SELECT task_key FROM tasks WHERE session_id=?", (session_id,)):
            key = digest([self.namespace, session_id, task[0]])
            allowed.update({"autonomy-begin:" + key, "autonomy-publish:" + key})
        recovered: list[str] = []
        isolated: list[str] = []
        self.verify_journal()
        for row in self.db.execute("SELECT id,payload_hash FROM blocking_stages WHERE state='unknown'").fetchall():
            if row[0].startswith("autonomy-refresh:") and hasattr(self.backend, "reconcile_refresh"):
                result = None
                for candidate in self.db.execute("SELECT task_key FROM tasks WHERE session_id=?", (session_id,)):
                    if task_key and candidate[0] != task_key:
                        continue
                    task_data = self._task(session_id, candidate[0], active=False)
                    result = self.backend.reconcile_refresh(task_data, row[0])
                    if result and result.get("refresh_missing"):
                        result = None
                        if not self._bound_refresh(session_id, candidate[0], task_data, row[0], row[1]):
                            continue
                        # Preserve the uncertainty in a durable event. No retry,
                        # task success or state projection follows this decision.
                        with self._journal_transaction():
                            updated = self.db.execute(
                                "UPDATE stages SET state='owner_interrupted' WHERE id=? AND state='unknown' AND payload_hash=? RETURNING id", (row[0], row[1])
                            ).fetchone()
                            if updated:
                                self._event(
                                    "isolated:" + row[0],
                                    session_id,
                                    candidate[0],
                                    "refresh_isolated",
                                    {"operation": row[0], "borrow_id": task_data["borrow_id"], "payload_hash": row[1], "outcome": "unknown"},
                                )
                                isolated.append(row[0])
                        break
                    if result:
                        break
            elif row[0] in allowed:
                result = self.backend.reconcile(row[0]) if hasattr(self.backend, "reconcile") else None
            else:
                continue
            if result is not None:
                with self._journal_transaction():
                    self.db.execute("UPDATE stages SET state='complete',result=?,error='' WHERE id=?", (canonical(cleaned(result)), row[0]))
                recovered.append(row[0])
        return {"recovered_from_durable_core_receipts": recovered, "isolated_refreshes": isolated, "status": self.status(session_id)}

    def verify_journal(self) -> dict:
        """Recompute the event chain and raise on a mismatched predecessor or digest."""
        return self.journal.verify()

    def _journal_transaction(self) -> AbstractContextManager[None]:
        return self.journal.transaction()

    def record_desktop_finish(self, event_id: str, session_id: str, task_key: str, report_sha256: str, response: dict) -> dict:
        """Store the desktop finish response so a repeated report gets the same receipt."""
        return self._event(event_id, session_id, task_key, "desktop_finish_receipt", {"report_sha256": report_sha256, "response": response})

    def record_expired_task(self, event_id: str, session_id: str, task_key: str, proof: dict, *, replay: bool = False) -> dict:
        """Persist the verified expiry and both state transitions together."""
        with self._journal_transaction():
            if not replay:
                self.db.execute("UPDATE tasks SET state='interrupted' WHERE session_id=? AND task_key=?", (session_id, task_key))
                self.db.execute("UPDATE sessions SET state='OFF' WHERE id=?", (session_id,))
            return self._event(event_id, session_id, task_key, "desktop_task_expired", proof)

    def record_publication_hold(self, event_id: str, session_id: str, task_key: str, proof: dict) -> dict:
        """Journal the owner's durable hold before deactivating its session."""
        return self._event(event_id, session_id, task_key, "publication_held", proof)

    def _event(self, event_id: str, session_id: str, task_key: str, kind: str, body: dict) -> dict:
        return self.journal.append(event_id, session_id, task_key, kind, body)

    def _stage(
        self,
        operation_id: str,
        payload: dict,
        execute: Callable[[], dict],
        *,
        before_claim: Callable[[], object] | None = None,
    ) -> dict:
        payload_hash = digest(cleaned(payload))
        with self._journal_transaction():
            if before_claim is not None:
                before_claim()
            old = self.db.execute("SELECT * FROM stages WHERE id=?", (operation_id,)).fetchone()
            if old:
                if old["payload_hash"] != payload_hash:
                    raise ValueError("operation_idempotency_conflict")
                if old["state"] == "complete":
                    return json.loads(old["result"])
                if old["state"] == "not_dispatched" and old["error"] == "population_capacity_retire_or_revoke_agent":
                    raise ValueError("population_capacity_retire_or_revoke_agent")
                raise RuntimeError("operation_unresolved_requires_reconciliation:" + operation_id)
            self.db.execute("INSERT INTO stages(id,payload_hash,state,owner) VALUES(?,?,'inflight',?)", (operation_id, payload_hash, PROCESS_OWNER))
        # No journal lock is held over model or tool work.
        try:
            result = cleaned(execute())
            if operation_id.startswith("autonomy-slice:"):
                delivered = result.get("payload", result) if isinstance(result, dict) else None
                if not isinstance(delivered, dict) or not delivered.get("borrow_id"):
                    raise RuntimeError("borrow_receipt_missing_interrupt_task_and_start_new_task")
            if not isinstance(result, dict) or result.get("error"):
                raise RuntimeError("backend_stage_rejected:" + canonical(result))
        except BaseException as exc:
            with self._journal_transaction():
                state = (
                    "not_dispatched"
                    if operation_id.startswith(("autonomy-begin:", "autonomy-slice:")) and getattr(exc, "era_stage_no_model_dispatch", False) is True
                    else "unknown"
                )
                if operation_id.startswith("autonomy-refresh:") and isinstance(exc, LocalRefreshRejected):
                    state = "not_dispatched"
                    code = str(exc).split(":", 1)[0]
                elif operation_id.startswith("autonomy-begin:") and str(exc) == "population_capacity_retire_or_revoke_agent":
                    state = "not_dispatched"
                    code = "population_capacity_retire_or_revoke_agent"
                else:
                    code = type(exc).__name__
                self.db.execute("UPDATE stages SET state=?,error=? WHERE id=?", (state, code, operation_id))
            raise
        with self._journal_transaction():
            self.db.execute("UPDATE stages SET state='complete',result=? WHERE id=?", (canonical(result), operation_id))
        return result

    def _session(self, session_id: str, active: bool = True) -> dict:
        return self.journal.session(session_id, active)

    def session_binding(self, session_id: str, *, active: bool = False) -> dict:
        """Read a saved host-session binding, including closed sessions by default."""
        with self.lock:
            return self._session(session_id, active=active)

    def _task(self, session_id: str, task_key: str, *, active: bool = True) -> dict:
        return self.journal.task(session_id, task_key, active=active)

    def session_task(self, session_id: str, task_key: str, *, active: bool = True) -> dict:
        """Read the saved host task and enforce the requested session state."""
        with self.lock:
            return self._task(session_id, task_key, active=active)

    def _save_task(self, session_id: str, task_key: str, body: dict, state: str) -> None:
        self.journal.save_task(session_id, task_key, body, state)

    def activate(
        self,
        session_id: str,
        project_id: str,
        project_path: str | Path,
        client: str,
        build: str,
        capabilities: list[str],
        qualification: dict | None = None,
        learning: bool = True,
    ) -> dict:
        """Bind a session to a project and host. A conflicting project path or session binding is rejected."""
        for value, name in ((session_id, "session_id"), (project_id, "project_id"), (client, "client"), (build, "build")):
            _label(value, name)
        if type(learning) is not bool or not isinstance(capabilities, list):
            raise ValueError("invalid_activation")
        path = os.path.normcase(str(Path(project_path).expanduser().resolve()))
        qualified = bool(
            qualification
            and qualification.get("status") == "passed"
            and qualification.get("client") == client
            and qualification.get("build") == build
            and qualification.get("evidence_sha256")
            and REQUIRED_HOOKS <= set(capabilities)
        )
        # Qualification is accepted only through an owner-installed receipt.
        installed = self.root / "qualification.json"
        qualified = qualified and installed.is_file() and json.loads(installed.read_text("utf-8")) == qualification
        body = {
            "schema": POLICY,
            "session_id": session_id,
            "project_id": project_id,
            "project_path": path,
            "namespace": self.namespace,
            "client": client,
            "build": build,
            "capabilities": sorted(set(capabilities)),
            "learning": learning,
            "qualification": qualification if qualified else None,
            "status": "ACTIVE" if qualified else "LIMITED",
            "missing_hooks": sorted(REQUIRED_HOOKS - set(capabilities)),
            "qualification_required": not qualified,
            "delivery_ceiling": "host_context_accepted",
        }
        with self._journal_transaction():
            old_project = self.db.execute("SELECT path FROM projects WHERE id=?", (project_id,)).fetchone()
            if (
                (old_project and old_project[0] != path)
                or self.db.execute("SELECT 1 FROM project_bindings WHERE id=? AND path!=?", (project_id, path)).fetchone()
                or self.db.execute(
                    "SELECT 1 FROM sessions WHERE (body::json)->>'project_id'=? AND (body::json)->>'project_path'!=? LIMIT 1", (project_id, path)
                ).fetchone()
            ):
                raise ValueError("project_rebind_required")
            old_session = self.db.execute("SELECT body FROM sessions WHERE id=?", (session_id,)).fetchone()
            if old_session and json.loads(old_session[0]) != body:
                raise ValueError("session_activation_conflict_new_session_or_explicit_rebind")
            self.db.execute("INSERT OR IGNORE INTO projects VALUES(?,?)", (project_id, path))
            self.db.execute("INSERT OR IGNORE INTO project_bindings VALUES(?,?)", (project_id, path))
            self.db.execute(
                "INSERT INTO sessions VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state", (session_id, canonical(body), body["status"])
            )
            self._event("activate:" + digest(body), session_id, "", "activation", body)
        return body

    batch_fact_policy: str = "semantic"
    task_fact_policy: str = "semantic"

    def _apply_batch_policy(self, situation: dict, session_id: str, task_key: str) -> None:
        # The stored pair and the task-scoped projection journal survive both
        # expiration and replacement of the current proof (including upgrades).
        operation = "autonomy-facts:" + digest([self.namespace, session_id, task_key])
        disputed: set[str] = set()
        invalid = False
        stamp = 0.0
        for row in self.db.execute("SELECT result FROM stages WHERE (id=? OR id LIKE ?) AND state='complete'", (operation, operation + ":%")).fetchall():
            stage = json.loads(row[0])
            record = stage.get("readings", {}).get("batch")
            if not record:
                continue
            owner = self._task(session_id, task_key)
            scope = digest([self.namespace, session_id, owner["task_id"]])
            try:
                held = batch_policy.cancellations(TaskFragments(owner["envelope"]["text"], scope), record)
                if held:
                    observed = stage.get("observed_at", 0)
                    if type(observed) not in (int, float) or not 0 < observed <= time.time():
                        invalid = True
                    else:
                        stamp = max(stamp, observed)
                    disputed.update(held)
            except (KeyError, AttributeError, IndexError, TypeError, ValueError, OverflowError):
                invalid = True
        history = []
        for event in self.db.execute(
            "SELECT event_id,body FROM events WHERE session_id=? AND task_key=? AND kind='fact_projection' ORDER BY seq", (session_id, task_key)
        ):
            entry = json.loads(event["body"])
            if entry.get("fact") in batch_policy.BATCH_KEYS:
                history.append({**entry, "event_id": event["event_id"]})
        reason = batch_policy.restriction(situation, disputed, history, invalid=invalid, disputed_at=stamp if disputed and not invalid else 0)
        situation.pop("batch_restriction", None)
        if reason:
            situation["batch_restriction"] = reason
        facts, evidence = situation["facts"], situation.get("fact_evidence", {})
        status = evidence.get(batch_policy.STATUS, {})
        for action in ACTION_CONFIRMATIONS:
            if facts.get(action) is None:
                continue
            proof = evidence.get(action, {})
            expected = "active" if action == "shipment.approved_serial" else "cancelled"
            if (
                reason
                or facts.get(batch_policy.STATUS) != expected
                or facts[action] != batch_policy.current_serial(facts)
                or not status
                or proof.get("observed_at", 0) <= status["observed_at"]
            ):
                facts[action] = None
                evidence.pop(action, None)

    def _trusted_situation(self, situation: dict | None, *, session_id: str, task_key: str) -> dict:
        situation = json.loads(canonical(situation or {"goal": "", "relation": "", "constraints": [], "facts": {}}))
        for fact in list(situation.get("facts", {})):
            proof = situation.get("fact_evidence", {}).get(fact)
            expired = (
                not isinstance(proof, dict)
                or type(proof.get("expires_at")) not in (int, float)
                or type(proof.get("observed_at")) not in (int, float)
                or not proof.get("observed_at", float("inf")) <= time.time() <= proof["expires_at"]
            )
            trusted = not expired and self._verify_fact(fact, situation["facts"][fact], proof, session_id=session_id, task_key=task_key)
            if trusted is not True:
                situation["facts"][fact] = None
                situation.get("fact_evidence", {}).pop(fact, None)
        if situation.get("batch_restriction") or batch_policy.BATCH_KEYS.intersection(situation.get("facts", {})):
            with metric_stage("owner_verification"):
                self._apply_batch_policy(situation, session_id, task_key)
        return situation

    def _verify_fact(self, fact: str, value: object, proof: object, *, session_id: str, task_key: str) -> bool:
        if not isinstance(proof, dict) or not isinstance(proof.get("receipt"), dict):
            return False
        receipt = proof["receipt"]
        if receipt.get("namespace") != self.namespace or proof.get("adapter_policy") not in (POLICY, TASK_TEXT_POLICY, semantic_decision.POLICY):
            return False
        row = self.db.execute("SELECT body,chain,kind,session_id,task_key FROM events WHERE event_id=?", (receipt.get("event_id"),)).fetchone()
        if (
            not row
            or row["chain"] != receipt.get("sha256")
            or row["kind"] != "fact_projection"
            or row["session_id"] != session_id
            or row["task_key"] != task_key
        ):
            return False
        # A valid historical signature is not a current observation. A write,
        # revoke or later observation may have superseded this live-TTL receipt.
        # Only host projection installs a new current proof in the task state.
        current = self.db.execute("SELECT body FROM tasks WHERE session_id=? AND task_key=?", (session_id, task_key)).fetchone()
        stored = json.loads(current[0]) if current else {}
        adapter = proof["adapter_policy"]
        if adapter != POLICY:
            if fact in ACTION_CONFIRMATIONS or not getattr(self, "task_text_facts", True):
                return False
            if fact in BATCH_FIELDS:
                configured, pinned = self.batch_fact_policy, stored.get("batch_fact_policy", "fields")
            else:
                configured, pinned = self.task_fact_policy, stored.get("task_fact_policy", "fields")
            if configured == "host" or pinned == "host" or adapter != semantic_decision.POLICY:
                return False
        context = stored.get("situation", {})
        if context.get("fact_evidence", {}).get(fact) != proof:
            return False
        captured = json.loads(row["body"])
        if fact in ACTION_CONFIRMATIONS:
            status_proof = context.get("fact_evidence", {}).get(batch_policy.STATUS, {})
            if (
                not captured.get("batch_status_receipt")
                or captured["batch_status_receipt"] != status_proof.get("receipt", {}).get("sha256")
                or captured.get("batch_owner") != batch_policy.current_serial(context.get("facts", {}))
            ):
                return False
        if proof["adapter_policy"] == POLICY:
            # Previously signed readings cannot outlive a removed or reassigned binding.
            binding_id = captured.get("binding_id")
            if not isinstance(binding_id, str) or not binding_id:
                return False
            try:
                bindings = json.loads((self.root / "observation-bindings.json").read_text("utf-8"))
                approved = bindings.get(binding_id) if isinstance(bindings, dict) else None
                if not isinstance(approved, dict) or digest(approved) != captured.get("binding_sha256"):
                    return False
            except (OSError, ValueError):
                return False
        # A fact from the task text is valid only while its quote is still in the task as recorded.
        if (adapter != POLICY) != ("source" in captured):
            return False
        if adapter != POLICY:
            text = stored.get("envelope", {}).get("text", "")
            link = captured.get("value_binding")
            if not isinstance(link, dict):
                return False
            if adapter == semantic_decision.POLICY:
                operation = "autonomy-facts:" + digest([self.namespace, session_id, task_key])
                if "operation" in captured:
                    receipt_operation = captured["operation"]
                    if receipt_operation != operation and not (isinstance(receipt_operation, str) and receipt_operation.startswith(operation + ":")):
                        return False
                    operation = receipt_operation
                saved = self.db.execute("SELECT result FROM stages WHERE id=? AND state='complete'", (operation,)).fetchone()
                if not saved or not text:
                    return False
                fragments = TaskFragments(text, digest([self.namespace, session_id, stored["task_id"]]))
                if not semantic_decision.verify(fragments, captured["source"], value, fact, json.loads(saved[0]), link):
                    return False
        return (
            captured.get("fact") == fact
            and type(captured.get("value")) is type(value)
            and captured.get("value") == value
            and captured["observed_at"] == proof.get("observed_at")
            and captured["expires_at"] == proof.get("expires_at")
            and time.time() <= captured["expires_at"]
        )

    def checkpoint(self, session_id: str, event_id: str, turn_id: str, task_key: str = "") -> dict:
        """Record a turn boundary while keeping the task open. An identical event returns its prior receipt."""
        self._session(session_id)
        return self._event(event_id, session_id, task_key, "turn_checkpoint", {"turn_id": turn_id, "task_finished": False})

    def _interrupt_task(self, session_id: str, task_key: str) -> None:
        self._task(session_id, task_key)
        oid = "autonomy-publish:" + digest([self.namespace, session_id, task_key])
        if self.db.execute("SELECT 1 FROM stages WHERE id=? AND state IN ('inflight','unknown','complete')", (oid,)).fetchone():
            raise ValueError("publication_already_started")
        self.db.execute(
            "UPDATE tasks SET state='interrupted' WHERE session_id=? AND task_key=? AND state IN ('running','recovery_required','experience_staged')",
            (session_id, task_key),
        )

    def interrupt(self, session_id: str, event_id: str, task_key: str = "", reason: str = "host_interrupted") -> dict:
        """Record host interruption for a session or task. Its outcome remains unknown until reconciled."""
        self._session(session_id)
        with self._journal_transaction():
            if task_key:
                self._interrupt_task(session_id, task_key)
                scope = digest([self.namespace, session_id, task_key])
                self.db.execute(
                    "UPDATE stages SET state='owner_interrupted' WHERE state='unknown' AND (id IN (?,?,?) OR id LIKE ?)",
                    ("autonomy-begin:" + scope, "autonomy-slice:" + scope, "autonomy-facts:" + scope, "autonomy-facts:" + scope + ":%"),
                )
                pending = self._task(session_id, task_key, active=False).get("encoding_recovery_pending")
                if pending:
                    self.db.execute("UPDATE stages SET state='owner_interrupted' WHERE state='unknown' AND id=?", (pending,))
            return self._event(event_id, session_id, task_key, "interrupted", {"reason": reason, "task_success": None})

    def off(self, session_id: str) -> dict:
        """Disable the session and return the pending task states; their history remains in the journal."""
        self._session(session_id, active=False)
        with self._journal_transaction():
            self.db.execute("UPDATE sessions SET state='OFF' WHERE id=?", (session_id,))
        return {"session_id": session_id, "status": "OFF", "pending": self.status(session_id)["tasks"]}

    def status(self, session_id: str) -> dict:
        """Return the session binding, pending tasks, held publications and journal integrity status."""
        body = self._session(session_id, active=False)
        row = self.db.execute("SELECT state FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise ValueError("session_not_found")
        state = row[0]
        tasks = [{"task_key": r[0], "state": r[1]} for r in self.db.execute("SELECT task_key,state FROM tasks WHERE session_id=?", (session_id,))]
        unresolved = [dict(r) for r in self.db.execute("SELECT id,state,error FROM blocking_stages")]
        blocked = {item["id"] for item in unresolved}
        # Older owners could commit a replacement without a final marker. Use
        # the request/result pair to include those gaps in operator diagnostics.
        open_claims = self.db.execute(
            "SELECT c.event_id,t.body FROM events c JOIN tasks t ON t.session_id=c.session_id AND t.task_key=c.task_key "
            "WHERE c.session_id=? AND c.kind='encoding_recovery_requested' AND t.state IN ('running','recovery_required') "
            "AND NOT EXISTS (SELECT 1 FROM events r WHERE r.session_id=c.session_id AND r.task_key=c.task_key "
            "AND r.kind='encoding_recovery_result' AND r.event_id || ':claim'=c.event_id)",
            (session_id,),
        )
        for claim in open_claims:
            op = claim[0].removesuffix(":claim")
            if op not in blocked:
                status = "pending" if json.loads(claim[1]).get("encoding_recovery_pending") else "finalizing"
                unresolved.append({"id": op, "state": status, "error": ""})
        held = self.db.execute("SELECT task_key,event_id,chain FROM events WHERE kind='publication_held' AND session_id=? ORDER BY seq", (session_id,))
        return {
            **body,
            "status": state,
            "tasks": tasks,
            "held_publications": [dict(r) for r in held],
            "unresolved_operations": unresolved,
            "journal": self.verify_journal(),
        }
