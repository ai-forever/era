"""Versioned worker questions over an owner-reviewed, immutable catalog.

Selection may call an explicit external FA backend outside the journal lock.
Task intent is not environment evidence. All trust enters through
the signed host channel and owner-installed setup/observation bindings.
Legacy AutonomyService methods retain their original behavior.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path


from era.retrieval.query_response import _number
from ..experience.memory_readiness import strict_json
from ..foundation.autonomy_journal import canonical, cleaned, digest, _label
from ..foundation.runtime_io import read_bounded
from era.retrieval.query_types import ObservedPredicate, wire_object
from .host_signing import verify_host_event
from .query_delivery import QueryDelivery
from .query_tasks import _integer

# Imported names are re-exported: they are this module's public surface.
from .query_backends import JournalOnlyBackend as JournalOnlyBackend, QuerySelectionBackend as QuerySelectionBackend
from .query_catalog import CATALOG_SCHEMA as CATALOG_SCHEMA, QueryCatalogBackend as QueryCatalogBackend

OBSERVATION_BINDINGS_FILE = "query-host-bindings-v2.json"
MAX_OBSERVATION_BINDINGS_BYTES = 8 * 1024 * 1024


def load_observation_bindings(root: Path) -> tuple[dict, bytes]:
    """Read owner-installed observation bindings with a size limit; return values and raw bytes."""
    path = root / OBSERVATION_BINDINGS_FILE
    if not path.exists():
        return {}, b"{}"
    with path.open("rb") as stream:
        raw = read_bounded(stream, MAX_OBSERVATION_BINDINGS_BYTES, "observation_bindings_size_invalid")
    try:
        values = strict_json(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise ValueError("observation_bindings_invalid") from None
    if not isinstance(values, dict):
        raise ValueError("observation_bindings_invalid")
    return values, raw


class QueryService(QueryDelivery):
    """Versioned query service: signed host events over the delivery, execution and task layers."""

    def _accept_host_event(self, signed: dict[str, object]) -> dict[str, object]:
        body = signed.get("body", {})
        observation = body.get("observation", {}) if isinstance(body, dict) else {}
        event = observation.get("event") if isinstance(observation, dict) else None
        is_query_task = isinstance(body, dict) and self._is_query_task(body.get("session_id"), body.get("task_key"))
        query_hook = is_query_task and event in {"turn_checkpoint", "interrupted", "request_capture_incomplete"}
        if not query_hook and event not in {
            "setup_context_v2",
            "observation_source_v2",
            "query_context_invalidate_v2",
            "query_model_request_v2",
            "query_reference_model_request_v2",
        }:
            return super()._accept_host_event(signed)
        body = verify_host_event(self.root, signed)
        if body.get("namespace") != self.namespace:
            raise PermissionError("host_namespace_mismatch")
        sid, task_key, event_id = body["session_id"], body["task_key"], body["event_id"]
        with self._query_transaction():
            task = self._query_task(sid, task_key, active=False)
            # Signed replay is recorded but can never reinstall superseded proof.
            old = self.db.execute("SELECT body,chain FROM events WHERE event_id=?", (event_id,)).fetchone()
            event_digest = digest(body)
            if old:
                previous = json.loads(old["body"])
                if previous.get("signed_event_digest") != event_digest:
                    raise ValueError("host_event_idempotency_conflict")
                return {
                    "event_id": event_id,
                    "sha256": old["chain"],
                    "replayed": True,
                    **(
                        {k: previous[k] for k in ("level", "authorizes_action", "freshness_at_dispatch", "source_valid_until", "recorded_at")}
                        if previous.get("level") == "model_request_historical_observation"
                        else {}
                    ),
                    **previous.get("terminal_rejection", {}),
                }
            rejection = "query_task_not_running" if task["state"] != "running" else "query_task_deadline_expired" if time.time() >= task["deadline"] else None
            if rejection:
                # An authenticated late event is retained as rejected history.
                # It must not install facts, advance context, or renew a deadline.
                terminal = {"accepted": False, "terminal": True, "state": "rejected", "reason": rejection}
                receipt = self._qevent(
                    event_id,
                    sid,
                    task_key,
                    "query_host_rejected_v2",
                    {
                        "signed_event_digest": event_digest,
                        "event": event,
                        "observation": cleaned(observation),
                        "terminal_rejection": terminal,
                        "task_state": task["state"],
                        "task_deadline": task["deadline"],
                    },
                )
                return {**receipt, **terminal}
            late_response = None
            if event == "query_model_request_v2":
                saved = self._response(sid, task_key, observation["query_id"])
                if (
                    time.time() >= saved["valid_until"]
                    or saved["context_revision"] != task["context_revision"]
                    or saved["environment_revision"] != task["environment_revision"]
                ):
                    # The trusted host may report an exact past request after
                    # its context expired. This is history only: no proof of
                    # dispatch time, current applicability, or permission.
                    late_response = saved
            if late_response is None:
                task = self._expire_context(task)
            if query_hook:
                receipt = self._qevent(
                    event_id,
                    sid,
                    task_key,
                    "query_host_v2",
                    {"signed_event_digest": event_digest, "event": event, "turn_id": cleaned(str(observation.get("turn_id", ""))), "task_finished": False},
                )
                if event == "interrupted":
                    task["state"] = "interrupted"
                    task["terminal_outcome"] = "interrupted"
                    self._put_query_task(task)
                return dict(receipt)
            if event in {"query_model_request_v2", "query_reference_model_request_v2"}:
                historical = event == "query_reference_model_request_v2"
                response = wire_object(
                    self._reference_response(sid, task_key, observation["query_id"])
                    if historical
                    else late_response
                    if late_response is not None
                    else self._fresh_response(sid, task_key, observation["query_id"])
                )
                hash_field = "reference_sha256" if historical else "response_sha256"
                fragment, request = observation.get("fragment"), observation.get("request")
                if fragment != canonical(response) or observation.get(hash_field) != response[hash_field] or not isinstance(request, dict):
                    raise ValueError("query_observed_fragment_mismatch")
                texts = []
                inputs = request.get("messages", request.get("input", []))
                if isinstance(inputs, str):
                    texts.append(inputs)
                    inputs = []
                if inputs is None:
                    raise TypeError("model request messages are not iterable")
                for message in inputs:
                    if not isinstance(message, dict):
                        continue
                    content = message.get("content", message.get("output"))
                    if isinstance(content, str):
                        texts.append(content)
                    elif isinstance(content, list):
                        texts.extend(p.get("text", "") for p in content if isinstance(p, dict))
                if not any(fragment in text for text in texts):
                    raise ValueError("query_fragment_not_in_model_request")
                late = (
                    {
                        "level": "model_request_historical_observation",
                        "authorizes_action": False,
                        "freshness_at_dispatch": "NOT_ESTABLISHED",
                        "source_valid_until": response["valid_until"],
                        "recorded_at": time.time(),
                    }
                    if late_response is not None
                    else {}
                )
                receipt = self._qevent(
                    event_id,
                    sid,
                    task_key,
                    "query_host_history_v2" if late else "query_host_v2",
                    {
                        "signed_event_digest": event_digest,
                        "event": event,
                        "query_id": response["query_id"],
                        "level": "historical_reference_observed" if historical else "model_request_observed",
                        "request_sha256": digest(request),
                        hash_field: response[hash_field],
                        "material_manifest": response["material_manifest"],
                        **({"original_response_sha256": response["original_response_sha256"], "authorizes_action": False} if historical else {}),
                        **late,
                        "context_revision": response["context_revision"],
                        "application_verified": False,
                        "effect_verified": False,
                    },
                )
                return {**receipt, **late}
            if observation.get("expected_context_revision") != task["context_revision"]:
                raise ValueError("host_context_revision_mismatch")
            if event == "query_context_invalidate_v2":
                scope = observation.get("scope", "dynamic")
                if scope not in {"dynamic", "all"}:
                    raise ValueError("invalid_context_invalidation_scope")
                task["evidence"] = {} if scope == "all" else {name: proof for name, proof in task["evidence"].items() if proof.get("source_kind") == "setup"}
                task["context_revision"] += 1
                receipt = self._qevent(
                    event_id,
                    sid,
                    task_key,
                    "query_host_v2",
                    {
                        "signed_event_digest": event_digest,
                        "event": event,
                        "context_revision": task["context_revision"],
                        "reason": cleaned(str(observation.get("reason", "host_invalidation")))[:500],
                        "scope": scope,
                    },
                )
                self._put_query_task(task)
                return {**receipt, "context_revision": task["context_revision"]}
            bindings, _ = load_observation_bindings(self.root)
            approved = bindings.get(observation.get("binding_id"))
            if not isinstance(approved, dict):
                raise PermissionError("query_host_binding_not_approved")
            observed = _number(observation.get("observed_at"), "observed_at")
            if not time.time() - 60 <= observed <= time.time():
                raise ValueError("observation_time_outside_capture_window")
            projected: list[ObservedPredicate] = []
            if event == "setup_context_v2":
                if approved.get("kind") != "setup" or not approved.get("source_sha256"):
                    raise PermissionError("query_setup_descriptor_not_approved")
                envrev = _label(approved.get("environment_revision"), "environment_revision")
                ttl = _integer(approved.get("ttl_seconds"), 1, 3600, "setup_ttl")
                # A setup attestation is a replacement snapshot, also within
                # the same environment revision. Omitted/revoked capabilities
                # and prior dynamic state cannot survive a new descriptor.
                task["evidence"] = {}
                task["environment_revision"] = envrev
                for category in ("facts", "capabilities"):
                    values = approved.get(category, {})
                    if not isinstance(values, dict) or len(values) > 256:
                        raise ValueError("invalid_setup_values")
                    for name, value in values.items():
                        _label(name, "predicate")
                        if value is None or type(value) not in (str, bool, int, float) or (type(value) is float and not math.isfinite(value)):
                            raise ValueError("invalid_setup_value")
                        if category == "capabilities" and type(value) is not bool:
                            raise ValueError("capability_must_be_boolean")
                        projected.append(
                            {"kind": "capability" if category == "capabilities" else "fact", "name": name, "value": value, "expires_at": observed + ttl}
                        )
            else:
                if (
                    approved.get("kind") != "observation"
                    or approved.get("tool_name") != observation.get("tool_name")
                    or not approved.get("input_sha256")
                    or approved.get("input_sha256") != observation.get("input_sha256")
                    or observation.get("environment_revision") != task["environment_revision"]
                    or not task["environment_revision"]
                ):
                    raise PermissionError("query_observation_source_binding_mismatch")
                from ..experience.observation import project, validate_binding

                binding = validate_binding(approved["binding"])
                value = project(binding, observation.get("source_value"))
                kind = approved.get("predicate_kind", "fact")
                if kind not in {"fact", "capability"} or (kind == "capability" and type(value) is not bool):
                    raise ValueError("invalid_observation_predicate_kind")
                projected.append({"kind": kind, "name": binding["fact"], "value": value, "expires_at": observed + binding["ttl_seconds"]})
            if any(p["expires_at"] <= time.time() for p in projected):
                raise ValueError("observation_already_expired")
            task["context_revision"] += 1
            receipt = self._qevent(
                event_id,
                sid,
                task_key,
                "query_host_v2",
                {
                    "signed_event_digest": event_digest,
                    "event": event,
                    "binding_sha256": digest(approved),
                    "context_revision": task["context_revision"],
                    "environment_revision": task["environment_revision"],
                    "projected": projected,
                    "observed_at": observed,
                },
            )
            for value in projected:
                task["evidence"][value["kind"] + ":" + value["name"]] = {
                    **value,
                    "event_id": event_id,
                    "receipt_sha256": receipt["sha256"],
                    "observed_at": observed,
                    "source_kind": "setup" if event == "setup_context_v2" else "observation",
                }
            self._put_query_task(task)
            return {**receipt, "context_revision": task["context_revision"], "environment_revision": task["environment_revision"]}

    def interrupt(self, session_id: str, event_id: str, task_key: str = "", reason: str = "host_interrupted") -> dict:
        """Close a query-only task as interrupted or record an interruption through the legacy session path."""
        if self._is_query_task(session_id, task_key):
            return self.close_query_task_v2(session_id, task_key, event_id, "interrupted")
        return super().interrupt(session_id, event_id, task_key, reason)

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
        """Open a legacy task after checking that its key is free in the query-only protocol."""
        if self._is_query_task(session_id, task_key):
            raise ValueError("task_protocol_conflict")
        return super().begin_task(session_id, task_key, text, done_criteria, environment, agent_id, task_id, eligible_versions, protocol, situation, class_hint)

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
        """Close a query-only task or delegate legacy reports and publication to the autonomy service."""
        if self._is_query_task(session_id, task_key):
            if experience_candidates or application_reports:
                raise ValueError("query_v2_learning_requires_separate_review")
            return self.close_query_task_v2(session_id, task_key, event_id, outcome)
        return super().finish_task(
            session_id, task_key, event_id, outcome, journal, experience_candidates, application_reports, evidence, stage_only, result, mismatch, publish
        )

    def status(self, session_id: str) -> dict:
        """Return host session status augmented with the state of each query-only task."""
        result = super().status(session_id)
        result["query_tasks_v2"] = [
            {"task_key": row["task_key"], "state": row["state"], "queries": row["queries"], "context_revision": row["context_revision"]}
            for row in (json.loads(r[0]) for r in self.db.execute("SELECT body FROM query_tasks_v2 WHERE session_id=?", (session_id,)))
        ]
        return result
