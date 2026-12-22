"""Execution of one query: reservation, local or external selection, failure and recovery."""

from __future__ import annotations

import hashlib
import json
import time
from typing import cast
import uuid

from era.retrieval.query_request import prepare_selection, _optional_budget
from era.retrieval.query_response import build_response, _number, _retrieval_counts, PreparedResponse
from ..foundation.autonomy_journal import canonical, cleaned, digest, _label
from ..foundation.operation_metrics import operation_scope, stage
from .query_backends import QuerySelectionFailed, QuerySelectionInvalid, QuerySelectionPending, _performs_external_selection
from .query_catalog import QueryCatalogBackend
from era.retrieval.query_types import PreparedQuery, QueryRequest, QueryTask, WorkerResponse, wire_object
from .query_tasks import PROTOCOL, QueryTasks, _integer

_LOCAL_SELECT = QueryCatalogBackend.select


class QueryExecution(QueryTasks):
    """Selects material for a query and records exactly one durable result or failure."""

    def reconcile(self, session_id: str, task_key: str = "") -> dict:
        # A missing process is not proof of a provider outcome. Until a saved
        # result can be validated, preserve UNKNOWN and prohibit redispatch.
        """Recover query operation receipts for a query-only task, or delegate to the host journal."""
        if task_key and self._is_query_task(session_id, task_key):
            return self.reconcile_query_v2(session_id, task_key)
        return super().reconcile(session_id, task_key)

    def reconcile_query_v2(self, session_id: str, task_key: str, request_id: str | None = None) -> dict:
        """Finalize only an exact durable selection; never ask a model again.

        A reservation without a saved result remains unresolved. A saved result
        is validated against the original context and deadline, even when the
        caller has restarted. This is local journal recovery, not ledger repair.
        """
        self.query_status_v2(session_id, task_key, request_id)
        params = [session_id, task_key]
        clause = ""
        if request_id is not None:
            clause = " AND o.request_id=?"
            params.append(request_id)
        with self.lock:
            ids = [
                r[0]
                for r in self.db.execute(
                    "SELECT o.query_id FROM query_operations_v2 o JOIN query_selection_proofs_v2 p "
                    "ON p.query_id=o.query_id WHERE o.session_id=? AND o.task_key=? "
                    "AND o.state='pending'" + clause,
                    params,
                )
            ]
        for query_id in ids:
            with self._query_transaction():
                row = self.db.execute("SELECT state,body FROM query_operations_v2 WHERE query_id=?", (query_id,)).fetchone()
                if not row or row["state"] != "pending":
                    continue
                proof = self.db.execute("SELECT * FROM query_selection_proofs_v2 WHERE query_id=?", (query_id,)).fetchone()
                if proof is None:
                    raise ValueError("query_recovery_proof_mismatch")
                operation = json.loads(row["body"])
                saved = json.loads(proof["body"])
                if (
                    digest(saved) != proof["body_sha256"]
                    or saved["prepared"]["query_id"] != query_id
                    or saved["prepared"]["request_digest"] != operation["request_digest"]
                    or proof["owner_token"] != operation["owner_token"]
                ):
                    raise ValueError("query_recovery_proof_mismatch")
                owner = uuid.uuid4().hex
                operation["owner_token"] = owner
                saved["prepared"]["owner_token"] = owner
                self.db.execute("UPDATE query_operations_v2 SET body=? WHERE query_id=?", (canonical(operation), query_id))
                # Claim and finalization share the same transaction: a dead
                # recovery process cannot leave an owner transfer half-applied.
                try:
                    self.db.execute("SAVEPOINT recovered_selection")
                    self._complete_query(saved["prepared"], saved["result"], external=True)
                    self.db.execute("RELEASE SAVEPOINT recovered_selection")
                except Exception as exc:
                    self.db.execute("ROLLBACK TO SAVEPOINT recovered_selection")
                    self.db.execute("RELEASE SAVEPOINT recovered_selection")
                    self._record_external_failure(saved["prepared"], exc, saved["result"])
        return self.query_status_v2(session_id, task_key, request_id)

    def _save_external_selection(self, prepared: PreparedQuery, result: dict[str, object]) -> None:
        if not isinstance(result, dict) or cleaned(result) != result:
            raise ValueError("query_invalid_recovery_selection")
        stored = cleaned(wire_object(prepared))
        stored["original_question_sha256"] = digest(prepared["request"]["question"])
        stored["original_worker_claims_sha256"] = digest(prepared["request"]["worker_claims"])
        proof = {"schema": "era-query-selection-proof-v1", "prepared": stored, "result": result}
        encoded = canonical(proof)
        checksum = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._query_transaction():
            self._owned_external_operation(prepared)
            self.operations.save_proof(prepared["query_id"], prepared["owner_token"], encoded, checksum)

    def _owned_external_operation(self, prepared: PreparedQuery) -> dict[str, object]:
        operation = self.operations.pending(prepared["query_id"], prepared.get("owner_token"))
        if operation is None:
            raise ValueError("query_operation_owner_changed")
        return operation

    def query_v2(
        self,
        session_id: str,
        task_key: str,
        request_id: str,
        question: str,
        context_revision: int,
        response_budget: int | None = None,
        deadline: float | None = None,
        *,
        protocol_version: str = PROTOCOL,
        intent: dict | None = None,
        address: dict | None = None,
        worker_claims: dict | None = None,
        host_observation_refs: list[str] | None = None,
        parent_query_id: str | None = None,
        clarification_id: str | None = None,
    ) -> WorkerResponse:
        """Select material for the given context revision and bind the result to the exact request ID and payload."""
        if protocol_version != PROTOCOL:
            raise ValueError("unsupported_query_protocol")
        _label(request_id, "request_id")
        if not isinstance(question, str) or not question.strip() or len(question) > 16000:
            raise ValueError("invalid_question")
        _integer(context_revision, 0, 1000000, "context_revision")
        deadline = _number(deadline, "deadline")
        _optional_budget(response_budget, "response_budget", minimum=1)
        for name, value in (("intent", intent), ("address", address), ("worker_claims", worker_claims)):
            if value is not None and (not isinstance(value, dict) or len(canonical(value)) > 16000):
                raise ValueError("invalid_" + name)
        refs = host_observation_refs or []
        if not isinstance(refs, list) or len(refs) > 256 or any(not isinstance(r, str) or not r or len(r) > 256 for r in refs):
            raise ValueError("invalid_host_observation_refs")
        payload: QueryRequest = {
            "protocol_version": protocol_version,
            "namespace": self.namespace,
            "session_id": session_id,
            "task_key": task_key,
            "request_id": request_id,
            "question": question,
            "context_revision": context_revision,
            "response_budget": response_budget,
            "deadline": deadline,
            "intent": intent,
            "address": address,
            "worker_claims": worker_claims,
            "host_observation_refs": refs,
            "parent_query_id": parent_query_id,
            "clarification_id": clarification_id,
        }
        request_digest = digest(wire_object(payload))
        query_id = "q2:" + digest([self.namespace, session_id, task_key, request_id, request_digest])
        with operation_scope(query_id):
            return self._select_and_record(payload, request_digest, query_id)

    def _select_and_record(self, payload: QueryRequest, request_digest: str, query_id: str) -> WorkerResponse:
        session_id, task_key, request_id = payload["session_id"], payload["task_key"], payload["request_id"]
        with self.lock:
            with stage("db_read"):
                replay = self.receipts.replay(session_id, task_key, request_id, request_digest)
            if replay is not None:
                return cast(WorkerResponse, replay)
        # Only the built-in, side-effect-free local selector may speculate. A custom
        # selector keeps its previous exactly-once behavior on an identical request.
        optimistic = type(self.query_backend) is QueryCatalogBackend and getattr(self.query_backend.select, "__func__", None) is _LOCAL_SELECT
        with self._query_transaction(write=not optimistic):
            task = self._query_task(session_id, task_key)
            # Another writer may have completed the request before our reservation.
            replay = self.receipts.replay(session_id, task_key, request_id, request_digest)
            if replay is not None:
                return cast(WorkerResponse, replay)
            self._check_existing_operation(session_id, task_key, request_id, request_digest)
            task = self._expire_context(task, persist=not optimistic)
            prepared, selection_args = prepare_selection(
                task, self._context(task), payload, request_digest, query_id, time.time(), self.operations, self.receipts
            )
            selector = self.query_backend
            external_selector = selector if _performs_external_selection(selector) else None
            if external_selector is not None:
                prepared["owner_token"] = uuid.uuid4().hex
                receipt = self.operations.reserve(wire_object(prepared))
                task["queries"] += 1
                self._put_query_task(task)
                self._qevent(query_id + ":reserved", session_id, task_key, "query_selection_reserved_v2", receipt)
            elif not optimistic:
                result = self.query_backend.select(**selection_args)
                return self._complete_query(prepared, result, external=False)
        if optimistic:
            result = self.query_backend.select(**selection_args)
            built = build_response(self.namespace, task, prepared, result, external=False)
            with self._query_transaction():
                # An exact concurrent winner is authoritative, even if its answer differs from ours.
                replay = self.receipts.replay(session_id, task_key, request_id, request_digest)
                if replay is not None:
                    return cast(WorkerResponse, replay)
                self._check_existing_operation(session_id, task_key, request_id, request_digest)
                return self._complete_query(prepared, result, external=False, built=built, optimistic=True)
        # Never hold the journal's write transaction or the service lock while FA runs.
        external_result: dict[str, object] | None = None
        try:
            assert external_selector is not None
            external_result = external_selector.select(**selection_args, selection_context=prepared["selection_context"])
            self._save_external_selection(prepared, external_result)
            with self._query_transaction(write=False):
                current = self._query_task(session_id, task_key)
            self._assert_selection_current(self._expire_context(current, persist=False), prepared)
            built = build_response(self.namespace, current, prepared, external_result, external=True)
            with self._query_transaction():
                return self._complete_query(prepared, external_result, external=True, built=built)
        except BaseException as exc:
            failure = self._fail_external_query(prepared, exc, external_result)
            if isinstance(exc, Exception) and failure and failure["failure_kind"] == "retrieval":
                raise QuerySelectionFailed(failure) from exc
            raise

    def _check_existing_operation(self, session_id: str, task_key: str, request_id: str, request_digest: str) -> None:
        operation = self.operations.lookup(session_id, task_key, request_id)
        if operation:
            if operation["request_digest"] != request_digest:
                raise ValueError("query_idempotency_conflict")
            receipt = json.loads(operation["body"])["receipt"]
            error = (
                QuerySelectionPending
                if operation["state"] == "pending"
                else QuerySelectionFailed
                if receipt.get("failure_kind") == "retrieval"
                else QuerySelectionInvalid
            )
            raise error(receipt)

    def _fail_external_query(self, prepared: PreparedQuery, exc: BaseException, result: dict[str, object] | None) -> dict[str, object] | None:
        with self._query_transaction():
            return self._record_external_failure(prepared, exc, result)

    def _record_external_failure(self, prepared: PreparedQuery, exc: BaseException, result: dict[str, object] | None) -> dict[str, object] | None:
        request = prepared["request"]
        query_id = prepared["query_id"]
        operation = self.operations.pending(query_id, prepared.get("owner_token"))
        if operation is None:
            return None
        reported = getattr(exc, "retrieval_counts", None)
        if reported is None and isinstance(result, dict):
            reported = result.get("retrieval_counts")
        try:
            counts = _retrieval_counts({"retrieval_counts": reported}, external=True)
        except ValueError:
            counts = {"provider_attempts": None, "addressing_model_requests": None}
        reason = getattr(exc, "code", None)
        if not isinstance(reason, str):
            reason = str(exc) if str(exc).startswith("query_") or str(exc).startswith("stale_context") else "external_selection_failed"
        # Only known protocol codes enter the worker receipt, never raw provider text.
        if len(reason) > 160 or not all(c.isalnum() or c == "_" for c in reason):
            reason = "external_selection_failed"
        # Finalization rolled back its provisional expiry together with the
        # rejected response. Persist genuine TTL expiry with the failed receipt;
        # never extend evidence or make the discarded selection usable.
        availability = None
        if reason == "query_context_changed_during_selection":
            task = self._query_task(request["session_id"], request["task_key"])
            expired = [name for name, entry in task["evidence"].items() if time.time() >= entry["expires_at"]]
            if (
                expired
                and task["context_revision"] == request["context_revision"]
                and task["environment_revision"] == prepared["context"]["environment_revision"]
            ):
                task = self._expire_context(task)
                availability = {
                    "status": "unavailable",
                    "reason": "context_expired",
                    "stage": "selection_finalization",
                    "context_revision": task["context_revision"],
                    "expired_evidence_count": len(expired),
                    "automatic_retry": False,
                }
        receipt = {
            **operation["receipt"],
            "state": "failed",
            "reason": reason,
            "failure_kind": "retrieval" if hasattr(exc, "retrieval_counts") and hasattr(exc, "fa_trace") else "validation",
            "retrieval_counts": counts,
            "provider_attempts": counts["provider_attempts"],
            "accounting_state": "failed_no_automatic_retry",
            "response_tokens": 0,
        }
        if availability is not None:
            receipt["availability"] = availability
        operation["receipt"] = receipt
        fa_trace = getattr(exc, "fa_trace", None)
        if fa_trace is None and isinstance(result, dict):
            fa_trace = result.get("fa_trace")
        operation["fa_trace"] = cleaned(fa_trace)
        self.operations.finish(query_id, "failed", operation)
        self._qevent(
            query_id + ":failed",
            request["session_id"],
            request["task_key"],
            "query_selection_failed_v2",
            {"receipt": receipt, "fa_trace": cleaned(fa_trace), "error_type": type(exc).__name__},
        )
        if isinstance(exc, Exception):
            try:
                setattr(exc, "receipt", receipt)
            except (AttributeError, TypeError):
                pass
        return receipt

    @staticmethod
    def _assert_selection_current(task: QueryTask, prepared: PreparedQuery) -> None:
        payload = prepared["request"]
        if payload["context_revision"] != task["context_revision"] or prepared["context"]["environment_revision"] != task["environment_revision"]:
            raise ValueError("query_context_changed_during_selection")
        if time.time() >= payload["deadline"] or payload["deadline"] > task["deadline"]:
            raise ValueError("query_deadline_expired_during_selection")

    def _complete_query(
        self, prepared: PreparedQuery, result: dict[str, object], *, external: bool, built: PreparedResponse | None = None, optimistic: bool = False
    ) -> WorkerResponse:
        operation = self._owned_external_operation(prepared) if external else None
        payload = prepared["request"]
        session_id, task_key, request_id = payload["session_id"], payload["task_key"], payload["request_id"]
        query_id = prepared["query_id"]
        task = self._expire_context(self._query_task(session_id, task_key))
        self._assert_selection_current(task, prepared)
        if optimistic:
            if task["queries"] >= task["limits"]["max_queries"]:
                raise ValueError("query_budget_exhausted")
            parent = payload["parent_query_id"]
            if parent and self.operations.clarification_used(session_id, task_key, parent):
                raise ValueError("clarification_already_answered")
        # Journal recovery constructs the response in its existing atomic owner-transfer transaction.
        if built is None:
            built = build_response(self.namespace, task, prepared, result, external=external)
        response = built.response
        total_limit = task["limits"]["max_total_response_tokens"]
        if total_limit is not None and task["response_tokens"] + built.tokens > total_limit:
            raise ValueError("total_response_budget_exhausted")
        if (external or optimistic) and hasattr(self.query_backend, "validate_response"):
            self.query_backend.validate_response(response)
        if time.time() >= response["valid_until"]:
            raise ValueError("query_source_expired_during_selection")
        self._qevent(query_id + ":diagnostics", session_id, task_key, "query_selection_trace_v2", built.trace)
        if not external:
            task["queries"] += 1
        task["response_tokens"] += built.tokens
        self._put_query_task(task)
        self.receipts.save(session_id, task_key, request_id, prepared["request_digest"], query_id, built.response_json)
        self._qevent(query_id, session_id, task_key, "query_prepared_v2", built.event)
        if operation is not None:
            counts = built.retrieval_counts
            operation["receipt"] = {
                **cast(dict[str, object], operation["receipt"]),
                "state": "completed",
                "retrieval_counts": counts,
                "provider_attempts": counts["provider_attempts"],
                "accounting_state": "selection_completed",
                "response_tokens": built.tokens,
                "response_sha256": response["response_sha256"],
            }
            self.operations.finish(query_id, "completed", operation)
        return response

    def failed_query_id_for_receipt(self, session_id: str, task_key: str, request_id: str, receipt: dict) -> str | None:
        """Return the failed query ID only when the supplied receipt matches the saved task and request."""
        with self.lock:
            row = self.operations.lookup(session_id, task_key, request_id)
            if row and row["state"] == "failed" and json.loads(row["body"]).get("receipt") == receipt:
                return row["query_id"]
            return None
