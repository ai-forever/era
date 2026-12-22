"""Core-memory adapter used by the session service."""

from __future__ import annotations
from collections.abc import Iterator
from contextlib import contextmanager
import json

from ..foundation.autonomy_journal import canonical, digest
from ..experience import worker_context


class LocalRefreshRejected(ValueError):
    """The local transaction rejected a refresh without durable effects."""


class PublicationInterrupted(RuntimeError):
    """Public recovery instructions without the private model response or request."""

    def __init__(self, result: dict, operation_id: str) -> None:
        from ..foundation.failure_codes import PUBLIC_COMPONENT_CODES

        error = result.get("error")
        info = error if isinstance(error, dict) else {}
        reason = info.get("error_type")
        allowed = PUBLIC_COMPONENT_CODES | {"token_limit", "call_limit", "budget", "deadline"}
        self.reason = reason if isinstance(reason, str) and reason in allowed else "operation_interrupted"
        self.operation_id = operation_id
        self.core_retryable = info.get("retryable") is True
        self.automatic_retry = False
        self.action = "settle_publications_with_owner_key"
        super().__init__(f"FA_publication_not_complete_{self.reason}:core_retryable={self.core_retryable}:automatic_retry=False:action={self.action}")


class CoreBackend:
    """Only this adapter touches core memory; all model work remains inside Era."""

    def bind_namespace(self, namespace: str) -> None:
        """Bind the database to an owner namespace. A conflicting existing binding raises PermissionError."""
        from ..storage import database as db

        with db.atomic():
            db.memory_rows().bind_namespace(namespace)

    @contextmanager
    def caller(self, session: dict) -> Iterator[None]:
        """Set the active project and client for a core call and restore the preceding context on exit."""
        from ..foundation import runtime

        token = runtime.set_caller({"client": session["client"], "session": session["session_id"], "project": session["project_id"]})
        try:
            yield
        finally:
            runtime.reset_caller(token)

    def begin(self, session: dict, envelope: dict, operation_id: str) -> dict:
        """Bind an existing task or submit a new one and return its task, agent and passport."""
        from ..experience import fa
        from ..storage import database as db

        with self.caller(session):
            task_id, agent_id = envelope.get("task_id"), envelope.get("agent_id")
            if task_id or agent_id:
                if not task_id or not agent_id:
                    raise ValueError("existing_task_and_agent_required_together")
                row = db.memory_rows().task_owner(task_id)
                if not row or row["agent_id"] != agent_id or row["project"] != session["project_id"]:
                    raise PermissionError("existing_task_binding_mismatch")
                return {"task_id": task_id, "agent_id": agent_id, "passport": fa.passport_view(agent_id)}
            result = fa.submit_task(
                envelope["text"],
                env=envelope["environment"],
                done_criteria=envelope["done_criteria"],
                class_hint=envelope.get("class_hint", ""),
                operation_id=operation_id,
            )
            task_id = result.get("task_id")
            if not task_id:
                raise RuntimeError("FA_task_admission_incomplete:" + canonical(result))
            passport = result.get("agent")
            if not passport:
                assembled = fa.assemble_agent(task_id)
                passport = assembled.get("passport")
                if not passport and str((assembled.get("gate") or {}).get("reason", "")).startswith("Active population limit "):
                    raise ValueError("population_capacity_retire_or_revoke_agent")
                if not passport:
                    raise RuntimeError("FA_agent_assembly_incomplete:" + canonical(assembled))
            return {"task_id": task_id, "agent_id": passport["id"], "passport": passport}

    def retrieve(self, session: dict, task: dict, budget: int, query: str | None) -> dict:
        """Borrow eligible experience for the task and return its delivery payload and functional situation."""
        from ..experience import borrows, memory, beacon
        from ..models import llm
        from ..foundation.llm_errors import LLMError, LLMSchemaError
        from ..storage import database as db

        with self.caller(session), worker_context.task_scope(session, task):
            unavailable = None
            recovery = task.get("encoding_recovery_operation")

            def borrow() -> dict:
                if recovery and unavailable:
                    return {"payload": {**task["slice"], "availability": unavailable}}
                with db.atomic():
                    if recovery:
                        borrows.supersede_unavailable(task["borrow_id"], task["task_id"], task["agent_id"])
                    payload = borrows.borrow_slice_for_task(
                        task["agent_id"],
                        task["task_id"],
                        budget=budget,
                        query=query,
                        eligible_versions=task["envelope"].get("eligible_versions"),
                        protocol=task["envelope"]["protocol"],
                        situation=task["situation"],
                        unavailable=unavailable,
                    )
                    if recovery and not payload.get("borrow_id"):
                        raise RuntimeError("recovery_borrow_not_created")
                return {"autonomy_context": task["situation"], "payload": payload}

            if recovery or not task["situation"].get("goal") or not task["situation"].get("relation"):
                # An address cannot select experience from an empty installation.
                # Keep the normal receipt/validation path and its empty snapshot in
                # the same transaction as this proof; never infer eligible emptiness.
                with db.atomic():
                    if not recovery and not db.memory_rows().any_artifacts():
                        return borrow()
                with llm.call_scope(task_id=task["task_id"], operation_id=recovery or "autonomy-address:" + task["task_id"], phase="autonomy_address"):
                    previous = task["situation"]
                    try:
                        encoded = memory.resolve_situation(
                            task["envelope"]["text"],
                            facts=previous.get("facts"),
                            capabilities=previous.get("capabilities"),
                            constraints=previous.get("constraints"),
                            **({"batch_restriction": previous["batch_restriction"]} if previous.get("batch_restriction") else {}),
                            task_scope=digest([session["namespace"], session["session_id"], task["task_id"]]),
                            eligible_versions=task["envelope"].get("eligible_versions"),
                        )
                    except (memory.SituationEncodingError, LLMError) as exc:
                        if isinstance(exc, LLMSchemaError):
                            code = "response_schema"
                        elif isinstance(exc, LLMError):
                            # A confirmed provider refusal completed this request.
                            # Network loss, telemetry errors and ambiguous attempts
                            # must still enter the unresolved operation journal.
                            if type(exc) is not LLMError or exc.status_code != 429 or exc.error_type != "rate_limit" or exc.net_loss:
                                raise
                            code = "rate_limit"
                        else:
                            code = "independent_readings_disagree" if str(exc) == "independent_readings_disagree" else "unsupported_situation"
                        unavailable = {
                            "status": "unavailable",
                            "reason": "protocol_failure",
                            "stage": "situation_encoding",
                            "response_sha256": getattr(exc, "response_sha256", None),
                            "error_code": code,
                            "operation_id": recovery or "autonomy-address:" + task["task_id"],
                            "automatic_retry": False,
                        }
                        if isinstance(exc, memory.SituationEncodingError):
                            if exc.disagreement_fields:
                                unavailable["disagreement_fields"] = list(exc.disagreement_fields)
                            if exc.catalog_evidence and task["envelope"].get("eligible_versions") is None:
                                unavailable["catalog_evidence"] = exc.catalog_evidence
                    else:
                        if previous.get("batch_restriction"):
                            encoded["batch_restriction"] = previous["batch_restriction"]
                        task["situation"] = beacon.normalize_situation({**encoded, "fact_evidence": previous.get("fact_evidence", {})})
            return borrow()

    def ground_task_facts(self, session: dict, task: dict, trace: dict) -> dict:
        """Resolve unknown preconditions using the task's pinned policy. No automatic replay."""
        from ..experience import task_facts, semantic_reading
        from ..foundation.semantic_protocol import field_definition

        def fact_role(key: str) -> str:
            if key in BATCH_FIELDS:
                return "status" if key == "batch.status" else "identifier"
            return (field_definition(key) or {}).get("role", "host")

        from ..foundation.task_fact_protocol import ACTION_CONFIRMATIONS, BATCH_FIELDS
        from ..foundation.llm_errors import LLMSchemaError
        from ..models import llm

        with self.caller(session):
            try:
                conditions = task_facts.blocked_conditions(trace)
                requested = [
                    c
                    for c in conditions
                    if c["fact"] not in ACTION_CONFIRMATIONS and not (task.get("batch_fact_policy") == "host" and c["fact"] in BATCH_FIELDS)
                ]
                if not requested:
                    return {"facts": [], "unconfirmed_roles": sorted({fact_role(c["fact"]) for c in conditions})}
                scope = digest([session["namespace"], session["session_id"], task["task_id"]])
                with (
                    worker_context.task_scope(session, task),
                    llm.call_scope(
                        task_id=task["task_id"], operation_id=task.get("fact_operation") or "autonomy-facts:" + task["task_id"], phase="autonomy_facts"
                    ),
                ):
                    result = semantic_reading.establish(
                        task["envelope"]["text"],
                        scope,
                        requested,
                        batch_policy=task.get("batch_fact_policy", "fields"),
                        field_policy=task.get("task_fact_policy", "fields"),
                    )
                    facts = result["facts"]
            except LLMSchemaError:
                return {"facts": [], "rejected": "response_schema"}
            except task_facts.TaskFactError as exc:
                # Optional help only: a card that stays blocked is an ordinary result.
                return {"facts": [], "rejected": str(exc)}
            established = {entry["fact"] for entry in facts}
            missing = sorted({fact_role(c["fact"]) for c in conditions if c["fact"] not in established})
            return {**result, "unconfirmed_roles": missing}

    def refresh(self, session: dict, task: dict, situation: dict, operation_id: str, observation_receipt: dict) -> dict:
        """Re-evaluate the active borrow against the supplied situation and observation receipt."""
        from ..experience import borrows

        with self.caller(session), worker_context.task_scope(session, task):
            try:
                return borrows.refresh_delivery(
                    task["borrow_id"],
                    situation=situation,
                    operation_id=operation_id,
                    observation_receipt=observation_receipt,
                    query=task.get("follow_up", {}).get("query"),
                )
            except ValueError as exc:
                if str(exc).split(":", 1)[0] in {
                    "invalid_eligible_versions",
                    "eligible_source_version_unavailable",
                    "refresh_requires_open_borrow",
                    "refresh_requires_addressed_snapshot",
                    "refresh_source_snapshot_changed",
                    "refresh_source_section_changed",
                }:
                    raise LocalRefreshRejected(str(exc)) from exc
                raise

    def reconcile_refresh(self, task: dict, operation_id: str) -> dict | None:
        """Recover only a committed hash-chained revision for this exact task."""
        from ..experience import borrows
        from ..storage import database as db

        if not task.get("borrow_id"):
            return None
        with db.document_read():
            lease = db.borrow_records().borrow(task["borrow_id"])
            if not lease or (lease["task_id"], lease["agent_id"]) != (task["task_id"], task["agent_id"]):
                return None
            history = borrows.delivery_history(task["borrow_id"])
            matched = [revision for revision in history if revision["operation_id"] == operation_id]
            if not matched:
                # The chain includes all committed refreshes. An interrupted
                # attempt is never a successful delivery and must not be replayed.
                return {"refresh_missing": True, "borrow_id": task["borrow_id"]}
            if len(matched) == 1 and matched[0] == history[-1]:
                return matched[0]
        return None

    def validate_replay(self, session: dict, task: dict) -> bool:
        """A historic selection attests to delivery, not continued permission."""
        from ..experience import borrows, memory_reads, trajectory
        from ..storage import database as db

        bid = task["borrow_id"]
        with self.caller(session), db.document_read():
            lease = db.borrow_records().borrow(bid)
            if not lease or lease["task_id"] != task["task_id"] or lease["agent_id"] != task["agent_id"]:
                return False
            try:
                cards = borrows.execution_artifacts(bid, facts=task["situation"].get("facts"))
                previews = task["slice"].get("conditional_previews")
                if previews:
                    agent = db.borrow_records().agent_environment(lease["agent_id"])
                    if not agent or borrows.current_delivery(bid).get("conditional_previews") != previews:
                        return False
                    now = db.now()
                    for preview in previews:
                        current = memory_reads.revalidate_material(preview["artifact_id"], agent["env"], now, task["situation"].get("facts"))
                        if current["version"] != preview["version"] or current["title"] != preview["title"]:
                            return False
                trajectory.delivery_plan(bid)
            except (ValueError, PermissionError):
                return False
            return cards == task["slice"]["artifacts"]

    def seal_evidence(self, task: dict, entries: list[dict]) -> dict:
        """Persist the host journal for this borrow and return the evidence receipt. An identical request reuses the saved result."""
        if not entries:
            return {"status": "unavailable"}
        from ..experience import operations
        from ..storage import database as db

        binding = {k: task[k] for k in ("task_id", "agent_id", "borrow_id")}
        payload = {"binding": binding, "journal": entries, "adapter_authenticated": True, "captured_by": "era-autonomy-host-v1"}
        oid, admitted, replay = operations.begin("session_evidence", "session_evidence:" + task["borrow_id"], payload)
        if not admitted:
            if replay is None:
                raise RuntimeError("autonomy_replay_missing")
            return replay
        with db.atomic():
            return operations.complete(oid, payload)

    def publish(self, session: dict, task: dict, report: dict, operation_id: str) -> dict:
        """Close the borrow and submit the worker's report through the core admission path."""
        from ..experience import reports

        with self.caller(session), worker_context.task_scope(session, task):
            close = json.loads(
                reports.era_close_borrow(
                    task["borrow_id"],
                    task["agent_id"],
                    "успех" if report["outcome"] == "success" else "неудача",
                    learn=True,
                    applied_ids=",".join(r["artifact_id"] for r in report["application_reports"] if isinstance(r, dict) and r.get("applied") is True),
                    protocol=task["envelope"]["protocol"],
                    application_reports=report["application_reports"],
                    mismatch=report.get("mismatch", ""),
                )
            )
            if close.get("error"):
                raise RuntimeError("borrow_close_failed:" + canonical(close))
            result = json.loads(
                reports.era_report_work(
                    task["agent_id"],
                    task["task_id"],
                    report["journal"],
                    report["result"],
                    learn=True,
                    operation_id=operation_id,
                    new_experiences=report["experience_candidates"],
                )
            )
            if result.get("error") or result.get("operation_state") in {"unknown", "failed", "pending"}:
                raise PublicationInterrupted(result, operation_id)
            return result

    def reconcile(self, operation_id: str) -> dict | None:
        """Read settled core receipts only; never repeat a provider request."""
        from ..storage import database as db
        from ..experience import fa

        row = db.memory_rows().operation_receipt(operation_id)
        if not row or row["state"] != "completed":
            return None
        result = json.loads(row["result"])
        if operation_id.startswith("autonomy-begin:"):
            task = db.memory_rows().task_owner(result.get("task_id"))
            if not task or not task["agent_id"]:
                return None
            return {"task_id": result["task_id"], "agent_id": task["agent_id"], "passport": fa.passport_view(task["agent_id"])}
        return result if operation_id.startswith("autonomy-publish:") else None
