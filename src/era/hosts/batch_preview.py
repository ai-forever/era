"""Owner-only, read-only comparison with a separate interpretation and decision journal."""

from __future__ import annotations

import json
import time
from pathlib import Path
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Protocol

from ..core.entity_facts import build_entity_request, project
from ..core.situation_fragments import TaskFragments
from ..experience.entity_preview import candidates, evaluate_cards
from ..foundation.entity_protocol import DICTIONARY, POLICY, entity_format
from ..foundation.runtime_io import digest, write_json
from ..models import llm
from .autonomy_core import POLICY as HOST_POLICY

if TYPE_CHECKING:
    from ..models.model_role_transport import ModelRoleTransport
    from .autonomy import AutonomyService


class _Owner(Protocol):
    @property
    def models(self) -> object: ...

    @property
    def service(self) -> AutonomyService: ...

    def _is_active(self) -> bool: ...


class _PreviewBackend(Protocol):
    @property
    def owner(self) -> _Owner: ...

    def _model_scope(self, operation_id: str) -> AbstractContextManager[ModelRoleTransport]: ...

    def caller(self, session: dict) -> AbstractContextManager[None]: ...


def _snapshot(owner: _Owner, sid: str, key: str, contracts: dict[str, dict]) -> dict:
    service = owner.service
    task = service.session_task(sid, key)
    if not owner._is_active() or task["state"] not in ("running", "recovery_required") or task.get("pending_observation"):
        raise ValueError("preview_not_current")
    from .owner_lifecycle import lease_active

    if not task.get("borrow_id") or not lease_active(task) or task["slice"].get("availability"):
        raise ValueError("current_query_required")
    trace = task["slice"].get("selection_trace") or {}
    trusted = service._trusted_situation(task["situation"], session_id=sid, task_key=key)
    host = {
        k: trusted["facts"][k] for k, v in trusted.get("fact_evidence", {}).items() if v.get("adapter_policy") == HOST_POLICY and k in trusted.get("facts", {})
    }
    return {
        "scope": digest([service.namespace, sid, key, task["task_id"]]),
        "text": task["envelope"]["text"],
        "borrow": task["borrow_id"],
        "revision": task["slice"].get("revision"),
        "address": trace.get("resolution", {}),
        "graph_revision": trace.get("graph_revision"),
        "fact_revision": service._fact_version(task),
        "cards": candidates(trace, contracts),
        "context": trusted.get("facts", {}),
        "host": host,
        "policy": task.get("batch_fact_policy", service.batch_fact_policy),
    }


def _interpret(backend: _PreviewBackend, folder: Path, scope: str, fragments: TaskFragments) -> tuple[dict, bool]:
    system, user = build_entity_request(fragments)
    identity = {
        "scope": scope,
        "policy": POLICY,
        "dictionary": DICTIONARY,
        "source": fragments.task_sha256,
        "request": digest([system, user, entity_format()]),
        "model": digest(backend.owner.models),
    }
    key = digest(identity)
    record = folder / (key + ".json")
    if record.exists():
        saved = json.loads(record.read_text("utf8"))
        if saved.get("identity") != identity or saved.get("checksum") != digest(saved.get("result")):
            raise ValueError("invalid_preview_record")
        if saved["result"]["projection"] != project(fragments, saved["result"]["response"]):
            raise ValueError("invalid_preview_projection")
        return saved["result"], True
    # Reserve once before model dispatch. An interruption must not silently resend a paid request.
    try:
        with (folder / (key + ".claim")).open("xb") as stream:
            stream.write(key.encode("ascii"))
            stream.flush()
    except FileExistsError:
        raise RuntimeError("unresolved_preview_no_automatic_retry") from None
    started = time.perf_counter()
    with backend._model_scope("batch-preview:" + key) as transport:
        answer = llm.ask_role_json("fa", "fast", system, user, repair_json=False, response_format=entity_format())
    evidence = project(fragments, answer)
    usage = [{k: row.get(k) for k in ("cost_usd", "financial_status", "state", "total_tokens")} for row in transport.records]
    result = {"response": answer, "projection": evidence, "calls": usage, "elapsed_s": time.perf_counter() - started}
    write_json(record, {"identity": identity, "result": result, "checksum": digest(result)})
    return result, False


def preview(backend: _PreviewBackend, sid: str, key: str, contracts: dict[str, dict]) -> dict:
    """Compare preconditions for addressed versions without modifying the owner's normal slice."""
    owner = backend.owner

    if not owner.service.task_text_facts:
        raise ValueError("task_text_facts_disabled")
    session = owner.service.session_binding(sid, active=True)
    with backend.caller(session):
        before = _snapshot(owner, sid, key, contracts)
        if not before["cards"]:
            return {"mode": "shadow", "reason": "no_addressed_batch", "decisions": [], "model_calls": 0}
        folder = owner.service.root / "batch-preview"
        folder.mkdir(exist_ok=True)
        fragments = TaskFragments(before["text"], before["scope"])
        result, reused = _interpret(backend, folder, before["scope"], fragments)
        if before != _snapshot(owner, sid, key, contracts):
            raise ValueError("stale_preview_revision")
        projection = result["projection"]
        decisions = evaluate_cards(projection, before["cards"], context=before["context"], host=before["host"])
        identity = digest([before, projection])
        record = {
            "mode": "shadow",
            "decision_id": identity,
            "projection": projection,
            "address": before["address"],
            "revision": before["revision"],
            "fact_revision": before["fact_revision"],
            "graph_revision": before["graph_revision"],
            "cards": before["cards"],
            "decisions": decisions,
            "interpretation_calls": result["calls"],
            "interpretation_s": result["elapsed_s"],
        }
        dest = folder / (identity + ".decision.json")
        if not dest.exists():
            write_json(dest, record)
        elif json.loads(dest.read_text("utf8")) != record:
            raise ValueError("invalid_preview_decision")
        return {**record, "model_calls": 0 if reused else len(result["calls"]), "reused": reused}
