"""Read-only, version-pinned observations for an exact recurrence in a shared namespace."""

from __future__ import annotations

import hashlib
import json
import re
import time
from contextlib import nullcontext
from typing import TYPE_CHECKING, Protocol

from ..core import worker_report
from ..core.situation_schema import valid_catalog_evidence
from ..foundation import config
from ..foundation.runtime_io import digest
from . import advice_scope

if TYPE_CHECKING:
    from ..storage.pg import PgConnection
    from .standalone_session import StandaloneSession


class _RecallOwner(Protocol):
    @property
    def owner(self) -> StandaloneSession: ...

    @property
    def db(self) -> PgConnection: ...

    @property
    def sid(self) -> str: ...

    @property
    def namespace(self) -> str: ...

    def _stored_receipt(self, snapshot: PgConnection, op: str) -> dict | None: ...

    def _expired(self, key: str) -> bool: ...

    def _recheck_fact(self, key: str, event: dict, statement: str, quote: str) -> dict: ...


def eligible(delivery: dict, envelope: dict, query: str | None) -> bool:
    """Do not relax a source/constraint conflict, a version fence, or any revocation."""
    if (
        delivery.get("artifacts") != []
        or delivery.get("historical")
        or delivery.get("clarification")
        or delivery.get("task_fact_verification")
        or query is not None
        or envelope.get("eligible_versions") is not None
        or not envelope.get("text")
        or "[redacted]" in json.dumps(envelope)
    ):
        return False
    failure = delivery.get("availability")
    if failure is None:
        return True
    if not isinstance(failure, dict):
        return False
    if "catalog_evidence" in failure:
        if not valid_catalog_evidence(failure):
            return False
        if "apps" in failure["catalog_evidence"]:
            return bool(
                advice_scope.scoped_apps(failure, envelope["text"])
                and not any(delivery.get(k) for k in ("execution_plan", "ready_to_execute", "complete_for_known_graph", "fallback", "conditional_previews"))
            )
    fields = failure.get("disagreement_fields")
    return bool(
        failure.get("stage") == "situation_encoding"
        and failure.get("error_code") == "independent_readings_disagree"
        and fields
        and (set(fields) <= {"goal", "relation", "subquestions"} or valid_catalog_evidence(failure))
    )


def observation(ref: dict, card: dict, *, task_text: str = "", pinned: str | None = None) -> dict | None:
    """Only material currently approved by Era. Never include a journal or its offsets."""
    if (
        card.get("status") not in (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON)
        or card.get("retired")
        or card.get("warning")
        or card.get("body", "").startswith("Type: fact\n")
        or (ref["id"], ref["version"]) != (card["id"], card["version"])
    ):
        return None
    if "note" in ref:
        if card.get("source_task_id") != ref["source_task_id"] or card.get("author_id") != ref["author_id"] or digest(card["body"]) != ref["body_sha256"]:
            return None
        # A failed task never donates a free-form instruction or an asserted effect.
        body = ref["note"]
        if ref.get("catalog_names") and task_text:
            from ..experience import catalog_focus

            # A pre-upgrade borrow must replay exactly the text it originally saw.
            if pinned is None or hashlib.sha256(body.encode()).hexdigest() != pinned:
                body = catalog_focus.present(task_text, ref["catalog_names"], body)
    else:
        body = re.sub(r"\nEvidence (?:journal\[\d+:\d+\]|tool) SHA256: [0-9a-f]{64}\Z", "", card["body"]).strip()
    if not body:
        return None
    return dict(
        id=card["id"], version=card["version"], mode="advice_only", executable=False, body=body, content_sha256=hashlib.sha256(body.encode()).hexdigest()
    )


def _references(network: _RecallOwner, key: str, envelope: dict) -> list[dict]:
    """Reuse the existing host request fingerprint and verify the corresponding publication."""
    selected = []
    with network.db.receipt_snapshot() as snapshot:
        rows = snapshot.execute(
            """SELECT p.operation,t.body,t.task_key FROM network_publications p
               JOIN tasks t ON t.task_key=p.task
               JOIN standalone_task_limits l ON l.task_key=p.task AND l.session_id=t.session_id
               WHERE t.session_id=? AND t.state='published' AND p.receipt IS NOT NULL AND p.task<>?
               AND l.request_hash=(SELECT request_hash FROM standalone_task_limits WHERE session_id=? AND task_key=?)
               ORDER BY p.operation""",
            (network.sid, key, network.sid, key),
        ).fetchall()
        for row in rows:
            donor = json.loads(row["body"])
            outcome = donor["report"]["outcome"]
            if donor["envelope"] != envelope or outcome not in ("success", "failure"):
                continue
            receipt = network._stored_receipt(snapshot, row["operation"])
            if not receipt or receipt.get("state") != "completed" or receipt.get("report_accepted") is not True:
                continue
            verified: list[dict] = []
            if network.owner.binding and network.owner.binding["session_id"] == network.sid and donor.get("host_steps_v1"):
                events = snapshot.execute(
                    """SELECT seq,kind,body,digest,event_id FROM events WHERE session_id=? AND task_key=?
                       AND kind IN ('host_observation','experience_review','task_result') ORDER BY seq""",
                    (network.sid, row["task_key"]),
                ).fetchall()
                # The owner's query work scope has already ended here. Replay
                # the configured intake policy only while reconstructing proof.
                extended = (getattr(network.owner, "config", None) or {}).get("unbounded_lessons") is True
                with worker_report.unbounded() if extended else nullcontext():
                    verified = advice_scope.verified_steps(
                        donor, receipt, network.sid, network.owner.binding["project_id"], row["operation"], [dict(e) for e in events]
                    )
            # One stable representation per admitted version, including replay.
            selected.extend(verified)
            if outcome == "success":
                covered = {(r["id"], r["version"]) for r in verified}
                selected.extend(r for r in receipt["admitted"] if (r["id"], r["version"]) not in covered)
    return selected


def recall(network: _RecallOwner, key: str, task: dict, delivery: dict, budget: int, query: str | None) -> list[dict]:
    """Pin only references on first read. Recheck live eligibility and content on each replay."""
    from ..experience import memory_reads
    from ..storage import database as db

    if not eligible(delivery, task["envelope"], query):
        return []
    bid = delivery["borrow_id"]
    eid = "network-advice:" + digest([network.namespace, network.sid, key, bid])
    previous = network.db.execute(
        "SELECT body,digest FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='network_advice'",
        (eid, network.sid, key),
    ).fetchone()
    # Pins constrain replay. They are never authority to bypass the current
    # publication, the donor evidence or the recipient's live permissions.
    refs = _references(network, key, task["envelope"])
    failure = delivery.get("availability")
    binding = {}
    if failure is not None:
        if not valid_catalog_evidence(failure):
            return []
        proof = failure["catalog_evidence"]
        allowed = proof["apps"] if "apps" in proof else [proof["app"]]
        refs = [r for r in refs if r.get("catalog_app") in allowed]
        binding["catalog_scope_sha256"] = digest([bid, task["envelope"], failure])
    pins_by_version = {}
    if previous:
        pinned = json.loads(previous[0])
        if digest(pinned) != previous[1] or pinned["borrow_id"] != bid or pinned.get("catalog_scope_sha256") != binding.get("catalog_scope_sha256"):
            return []
        pins_by_version = {(r["id"], r["version"]): r["content_sha256"] for r in pinned["refs"]}
        permitted = {(r["id"], r["version"]): r for r in refs}
        refs = [permitted[pair] for pair in pins_by_version if pair in permitted]
    seen: set[str] = set()
    items: list[dict] = []
    with db.document_read():
        lease = db.network_owner_records().active_lease(bid)
        if not lease or lease["closed_at"] is not None or lease["expires_at"] <= time.time() or lease["agent_id"] != task["agent_id"]:
            return []
        try:
            scope = advice_scope.live_scope(task, bid, lease["env"], failure, namespace=network.namespace, sid=network.sid) if refs else None
        except (ValueError, KeyError, TypeError, PermissionError):
            scope = None
        for ref in refs:
            if not scope or ref["id"] in seen or not advice_scope.source_matches(ref, scope):
                continue
            try:
                card = memory_reads.revalidate_material(ref["id"], lease["env"], db.now(), scope["facts"])
                if not advice_scope.applicable(card, scope, ref):
                    continue
                item = observation(
                    ref,
                    card,
                    task_text=task["envelope"]["text"],
                    pinned=pins_by_version.get((ref["id"], ref["version"])),
                )
            except (ValueError, PermissionError, KeyError, TypeError):
                continue
            if not item or (previous and item["content_sha256"] != pins_by_version[(ref["id"], ref["version"])]):
                continue
            cost = (len(json.dumps(item, ensure_ascii=False).encode()) + 3) // 4 + 16
            if cost <= budget:
                seen.add(ref["id"])
                items.append(item)
                budget -= cost
    if not previous:
        pins = [{k: item[k] for k in ("id", "version", "content_sha256")} for item in items]
        network.owner.service.journal.append(eid, network.sid, key, "network_advice", {"borrow_id": bid, "refs": pins, **binding})
    return items
