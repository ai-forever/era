"""Bind a selection request to its task, budget, dialogue and optional clarification."""

from era.storage.query_operations import QueryOperations
from era.storage.query_receipts import QueryReceiptStore
from era.foundation.autonomy_journal import cleaned, digest
from era.retrieval.query_types import PreparedQuery, QueryContext, QueryRequest, QueryTask


def _optional_budget(value: object, name: str, minimum: int = 64) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < minimum:
        raise ValueError("invalid_" + name)
    return value


def prepare_selection(
    task: QueryTask,
    context: QueryContext,
    payload: QueryRequest,
    request_digest: str,
    query_id: str,
    now: float,
    operations: QueryOperations,
    receipts: QueryReceiptStore,
) -> tuple[PreparedQuery, dict]:
    """Prepare inputs from one journal snapshot without mutating counters or dispatching work."""
    session_id, task_key = payload["session_id"], payload["task_key"]
    question, context_revision, deadline = payload["question"], payload["context_revision"], payload["deadline"]
    response_budget, refs = payload["response_budget"], payload["host_observation_refs"]
    parent_query_id, clarification_id = payload["parent_query_id"], payload["clarification_id"]
    intent, address, worker_claims = payload["intent"], payload["address"], payload["worker_claims"]
    if context_revision != task["context_revision"]:
        raise ValueError("stale_context_revision")
    if not now < deadline <= task["deadline"]:
        raise ValueError("query_deadline_expired_or_extended")
    if task["queries"] >= task["limits"]["max_queries"]:
        raise ValueError("query_budget_exhausted")
    response_limit = task["limits"]["max_response_budget"]
    total_limit = task["limits"]["max_total_response_tokens"]
    bounded = response_limit is not None or total_limit is not None
    if response_limit is not None and response_budget is not None and response_budget > response_limit:
        raise ValueError("response_budget_exceeded")
    limit = (response_budget if response_budget is not None else response_limit) if bounded else None
    _optional_budget(limit, "response_budget")
    if set(refs) - set(context["evidence_refs"]):
        raise PermissionError("stale_or_cross_task_evidence")
    rounds, root_query_id = 0, None
    if parent_query_id or clarification_id:
        if not parent_query_id or not clarification_id:
            raise ValueError("clarification_parent_and_id_required")
        parent = receipts.response(session_id, task_key, parent_query_id)
        matching = next((c for c in parent["clarifications"] if c["clarification_id"] == clarification_id), None)
        if not matching or matching["expected_context_revision"] > context_revision:
            raise ValueError("clarification_binding_mismatch")
        if parent["environment_revision"] != task["environment_revision"]:
            raise ValueError("clarification_environment_changed")
        if now >= matching["deadline"] or deadline > matching["deadline"]:
            raise ValueError("clarification_deadline_expired_or_extended")
        rounds = parent["clarification_round"] + 1
        root_query_id = parent["root_query_id"]
        if rounds > task["limits"]["max_clarification_rounds"]:
            raise ValueError("clarification_limit_exceeded")
        # An evidence check retains its question. A semantic prompt may
        # receive ordinary answer text; the original stays in dialogue.
        if matching["kind"] == "required_check" and digest(question) != parent["question_sha256"]:
            raise ValueError("clarification_cannot_replace_question")
        # Only observations installed since this parent (or unchanged
        # current refs) can resolve it; old expected revisions cannot.
        if operations.clarification_used(session_id, task_key, parent_query_id):
            raise ValueError("clarification_already_answered")
    dialogue: list[dict[str, object]] = []
    # One external worker per owner-bound session/task. Keep the opaque anchor
    # when the question, environment revision or clarification changes.
    if task.get("session_id", session_id) != session_id or task.get("task_key", task_key) != task_key:
        raise ValueError("external_worker_task_mismatch")
    anchor = digest(["era-query-worker-v1", session_id, task_key, task["task_id"], task["intent_sha256"]])
    selection_context: dict[str, object] = {
        "worker_context_id": anchor,
        "original_intent_sha256": task["intent_sha256"],
        "schema": "era-query-selection-context-v1",
        "operation_id": query_id,
        "query_id": query_id,
        "deadline": deadline,
        "context_revision": context_revision,
        "session_id": session_id,
        "task_key": task_key,
        "environment_revision": task["environment_revision"],
        "parent_query_id": parent_query_id,
        "clarification_id": clarification_id,
        "dialogue": dialogue,
    }
    # At most the task's query limit of prior exchanges. Ordinary
    # follow-ups need history too; none of it becomes host evidence.
    for previous, original in operations.dialogue(session_id, task_key):
        dialogue.append(
            {
                "query_id": previous["query_id"],
                "data_trust": "untrusted_task_dialogue_not_environment_evidence",
                "question": original.get("question"),
                "question_sha256": previous["question_sha256"],
                "intent": original.get("intent"),
                "worker_claims_unverified": original.get("worker_claims"),
                "selected_ids": [m["id"] for m in previous["material_manifest"]],
                "coverage": previous.get("coverage", []),
                "clarifications": previous["clarifications"],
                "source_context_revision": previous["context_revision"],
                "source_environment_revision": previous["environment_revision"],
                "historical_selection_not_current_authorization": True,
            }
        )
    dialogue.append(
        {
            "query_id": query_id,
            "question": cleaned(question),
            "data_trust": "untrusted_task_dialogue_not_environment_evidence",
            "intent": cleaned(intent or {}),
            "worker_claims_unverified": cleaned(worker_claims),
            "clarification_id": clarification_id,
        }
    )
    prepared: PreparedQuery = {
        "request": payload,
        "request_digest": request_digest,
        "query_id": query_id,
        "context": context,
        "rounds": rounds,
        "root_query_id": root_query_id,
        "now": now,
        "limit": limit,
        "bounded": bounded,
        "selection_context": selection_context,
    }
    selection_args = {
        "question": cleaned(question),
        "intent": cleaned(intent or {}),
        "facts": context["facts"],
        "capabilities": context["capabilities"],
        "address": cleaned(address),
        "budget": limit,
    }
    return prepared, selection_args
