"""Delivery, validity and historical references of saved query responses."""

from __future__ import annotations

import copy
import json
import time
from typing import cast

from era.retrieval.query_response import _number, _seal_response
from ..foundation.autonomy_journal import cleaned, digest
from ..foundation.operation_metrics import operation_scope
from era.retrieval.query_types import WorkerResponse, wire_object
from .query_tasks import PROTOCOL, _QueryEventReceipt
from .query_execution import QueryExecution


class QueryDelivery(QueryExecution):
    """Revalidates saved responses and records what the worker received and claimed to apply."""

    def validate_current_response(self, session_id: str, task_key: str, query_id: str) -> WorkerResponse:
        """Load the stored response and check its freshness and material bindings."""
        with self._query_transaction():
            return self._fresh_response(session_id, task_key, query_id)

    def _response(self, sid: str, key: str, query_id: str) -> WorkerResponse:
        # Completed receipts contain the serialized output of build_response.
        return cast(WorkerResponse, self.receipts.response(sid, key, query_id))

    def _fresh_response(self, sid: str, key: str, query_id: str) -> WorkerResponse:
        task = self._expire_context(self._query_task(sid, key))
        response = self._response(sid, key, query_id)
        if (
            time.time() >= response["valid_until"]
            or time.time() >= task["deadline"]
            or response["context_revision"] != task["context_revision"]
            or response["environment_revision"] != task["environment_revision"]
        ):
            raise PermissionError("query_response_stale_requires_new_query")
        if hasattr(self.query_backend, "validate_response"):
            self.query_backend.validate_response(response)
        return response

    def record_query_delivery_v2(
        self, session_id: str, task_key: str, query_id: str, event_id: str, response: dict, level: str = "prepared"
    ) -> _QueryEventReceipt:
        """Record a prepared response after comparing it with the current saved response."""
        if level != "prepared":
            raise PermissionError("query_delivery_observation_requires_signed_host")
        with operation_scope(str(query_id)), self._query_transaction():
            saved = self._fresh_response(session_id, task_key, query_id)
            if response != saved:
                raise ValueError("query_delivery_payload_mismatch")
            return self._qevent(
                event_id,
                session_id,
                task_key,
                "query_delivery_v2",
                {
                    "query_id": query_id,
                    "level": "prepared",
                    "response_sha256": saved["response_sha256"],
                    "material_manifest": saved["material_manifest"],
                    "context_revision": saved["context_revision"],
                    "application": "not_established",
                    "effect": "not_established",
                },
            )

    def query_validity_v2(self, session_id: str, task_key: str, query_id: str) -> dict:
        """Return the current response digest, expiration and context revision after revalidation."""
        with self._query_transaction():
            saved = self._fresh_response(session_id, task_key, query_id)
            return {
                "query_id": query_id,
                "current": True,
                "valid_until": saved["valid_until"],
                "response_sha256": saved["response_sha256"],
                "context_revision": saved["context_revision"],
            }

    def _reference_response(self, sid: str, key: str, query_id: str) -> dict[str, object]:
        """Recheck source safety, not applicability permission or a new query.

        Only an already delivered complete bundle can become historical memory.
        Every former proof is demoted, including static TRUE checks. Current
        FALSE evidence still blocks the whole bundle, including dependencies.
        """
        from ..core.card_contract import evaluate

        task = self._expire_context(self._query_task(sid, key))
        if time.time() >= task["deadline"]:
            raise PermissionError("query_task_deadline_expired")
        saved = self._response(sid, key, query_id)
        if not saved.get("materials") or saved.get("wire_schema") != "era-query-response-compact-v1":
            raise PermissionError("query_reference_has_no_verified_source_bundle")
        deliveries = self.db.execute("SELECT body FROM events WHERE session_id=? AND task_key=? AND kind='query_delivery_v2'", (sid, key))
        if not any((row := json.loads(r[0])).get("query_id") == query_id and row.get("response_sha256") == saved["response_sha256"] for r in deliveries):
            raise PermissionError("query_reference_not_previously_delivered")
        if not hasattr(self.query_backend, "validate_response"):
            raise PermissionError("query_reference_source_validation_unavailable")
        self.query_backend.validate_response(saved)
        diagnostic = saved["selection_diagnostics"]
        row = self.db.execute(
            "SELECT body FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='query_selection_trace_v2'",
            (diagnostic["trace_event_id"], sid, key),
        ).fetchone()
        if not row or digest(json.loads(row[0])) != diagnostic["trace_sha256"]:
            raise PermissionError("query_reference_source_trace_unavailable")
        candidates = json.loads(row[0])["selection"].get("candidate_materials", {})
        context = self._context(task)
        checks, materials, source_deadline = {}, [], task["deadline"]
        for original in saved["materials"]:
            full = candidates.get(original["id"], {})
            if (
                full.get("material_sha256") != original.get("source_material_sha256")
                or full.get("body_sha256") != original["body_sha256"]
                or full.get("version") != original["version"]
            ):
                raise PermissionError("query_reference_source_binding_mismatch")
            material = wire_object(copy.deepcopy(original))
            if full.get("valid_until") is not None:
                source_deadline = min(source_deadline, _number(full["valid_until"], "source_valid_until"))
            refs = []
            for condition in full.get("verified_checks", []) + full.get("required_checks", []):
                category = condition["category"]
                values = context["capabilities"] if category == "environment_capability" else context["facts"]
                if category != "task_intent" and (
                    values.get(condition["runtime_tool"]) is False if "runtime_tool" in condition else evaluate(condition, values) == "FALSE"
                ):
                    raise PermissionError("query_reference_current_condition_false")
                check = {"material_id": original["id"], **copy.deepcopy(condition), "state": "UNKNOWN"}
                check_id = digest(check)[:24]
                checks[check_id] = {"check_id": check_id, **check}
                refs.append(check_id)
            material.pop("verified_checks", None)
            material["required_check_refs"] = sorted(set(refs))
            material["applicability"] = "UNKNOWN"
            material["diagnostic_only"] = True
            material["original_material_sha256"] = digest(wire_object(original))
            material.pop("material_sha256")
            material["material_sha256"] = digest(material)
            materials.append(material)
        limit = saved["response_size"]["limit_tokens"]
        reference = {
            "protocol_version": PROTOCOL,
            "wire_schema": "era-query-reference-v1",
            "status": "historical_reference",
            "authorizes_action": False,
            "query_id": query_id,
            "original_response_sha256": saved["response_sha256"],
            "catalog_sha256": saved["catalog_sha256"],
            "context_revision": context["context_revision"],
            "environment_revision": context["environment_revision"],
            "source_context_revision": saved["context_revision"],
            "valid_until": source_deadline,
            "guidance": "You may use this preserved procedure to plan and perform its checks. Previous applicability proofs are invalid; verify current conditions before task actions. Ask a new query when fresh applicability or clarification is needed. This reference is not authorization.",
            "materials": materials,
            "required_checks": [checks[k] for k in sorted(checks)],
            "material_manifest": [{"id": m["id"], "version": m["version"], "body_sha256": m["body_sha256"], "material_sha256": digest(m)} for m in materials],
            "response_size": {"limit_tokens": limit, "charged_tokens": 0, "estimate_type": "utf8_json_bytes_div_4_ceiling"},
        }
        reference_tokens = _seal_response(reference, "reference_sha256")
        if limit is not None and reference_tokens > limit:
            raise PermissionError("query_reference_complete_bundle_exceeds_budget")
        return reference

    def query_reference_v2(self, session_id: str, task_key: str, query_id: str) -> dict:
        """Nonauthorizing historical memory; never changes query counts."""
        with self._query_transaction():
            return self._reference_response(session_id, task_key, query_id)

    def query_effect_v2(
        self, session_id: str, task_key: str, query_id: str, event_id: str, material_id: str, version: int, claim: str, evidence_refs: list[str] | None = None
    ) -> _QueryEventReceipt:
        """Record an application claim against a delivered material version and same-task evidence."""
        if type(version) is not int or version < 1:
            raise ValueError("application_material_not_delivered_version")
        if not isinstance(claim, str) or not claim.strip() or len(claim) > 4000:
            raise ValueError("invalid_application_claim")
        with self._query_transaction():
            response = self._fresh_response(session_id, task_key, query_id)
            material = next((m for m in response["material_manifest"] if m["id"] == material_id and m["version"] == version), None)
            if not material:
                raise ValueError("application_material_not_delivered_version")
            refs = [] if evidence_refs is None else evidence_refs
            if not isinstance(refs, list) or len(refs) > 32:
                raise ValueError("invalid_application_evidence_refs")
            for ref in refs:
                row = self.db.execute(
                    "SELECT 1 FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='query_host_v2'", (ref, session_id, task_key)
                ).fetchone()
                if not row:
                    raise PermissionError("application_evidence_binding_mismatch")
            return self._qevent(
                event_id,
                session_id,
                task_key,
                "query_application_claim_v2",
                {
                    "query_id": query_id,
                    "material": material,
                    "claim": cleaned(claim),
                    "evidence_refs": refs,
                    "application_verified": False,
                    "effect_verified": False,
                    "task_success_effect": None,
                },
            )
