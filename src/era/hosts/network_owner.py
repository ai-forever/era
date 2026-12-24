"""Restricted remote operations over the existing, single StandaloneSession owner."""

from typing import Callable
import json
import threading
from typing import cast
import time
from pathlib import Path

from .autonomy import digest
from .owner_lifecycle import checked_publication, reconcile_publication
from ..storage.pg import PgConnection
from .standalone_session import StandaloneSession
from .network_errors import RequestError as RequestError


from .network_access import _label, authorize as authorize


def _text(payload: dict, field: str, maximum: int, *, empty: bool = False) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        raise RequestError(400, "invalid_" + field)
    return value


def _report_fields(request: dict) -> dict:
    payload: dict = {field: _text(request, field, limit) for field, limit in (("outcome", 16), ("journal", 131072), ("result", 131072))}
    if payload["outcome"] not in {"success", "failure", "unknown", "interrupted"}:
        raise RequestError(400, "invalid_outcome")
    return payload


def _publication_receipt(publication: dict, original: list[str] | None = None, slots: list[dict] | None = None) -> dict:
    from .report_receipts import NativePublication, application_summary, version_decisions

    decisions: list[dict] = [dict(x) for x in version_decisions(cast(NativePublication, publication))]
    positions: dict[str, list[int]] = {}
    for pos, text in enumerate(original or []):
        positions.setdefault(text.replace("\r\n", "\n").strip("\n"), []).append(pos)
    ids = {}
    for candidate_index, slot in enumerate(slots or []):
        for aid in slot.get("addressed_artifact_ids") or [slot.get("artifact_id")]:
            if aid:
                ids[aid] = candidate_index
    labels = list(positions)
    for item in decisions:
        index = item.get("index", ids.get(item.get("id")))
        if type(index) is int and 0 <= index < len(labels):
            item.update(index=index, input_positions=positions[labels[index]], candidate_sha256=digest(labels[index]))
    verification = publication.get("verification") or {}
    return {
        "state": "completed",
        "report_accepted": publication.get("accepted") is True,
        "admitted": [{"id": a["id"], "version": a["version"]} for a in decisions if a["decision"] == "accepted"],
        "candidates": decisions,
        "index_basis": "zero_based_normalized",
        "application_verification": application_summary(verification),
    }


_FIELDS = {
    "open": {"text", "deadline", "class_hint", "done_criteria"},
    "query": {"query", "budget", "guidance"},
    "clarify_address": {"borrow_id", "revision", "clarification_id", "choice_id"},
    "retry_encoding": {"recovery_id"},
    "answer_clarification": {"clarification_id", "answer", "answer_kind"},
    "report": {
        "clarification_id",
        "clarification_answer",
        "operation",
        "outcome",
        "journal",
        "result",
        "experience_candidates",
        "positive_experience",
        "application_reports",
        "practice_protocol",
    },
    "close": set(),
    "observation": {"signed"},
    "receipt": {"operation"},
    "revoke": {"artifact", "reason"},
}
_PERMISSIONS = {
    "open": "read",
    "query": "read",
    "clarify_address": "guidance",
    "retry_encoding": "read",
    "answer_clarification": "read",
    "report": "publish",
    "receipt": "publish",
    "revoke": "revoke",
    "close": "read",
    "observation": "publish",
}


class NetworkOwner:
    def __init__(self, owner: StandaloneSession, grants_path: str | Path) -> None:
        self.owner = owner
        self.namespace = owner.config["namespace"]
        self.grants_path = grants_path
        self._committed: dict[str, str] = {}
        self._cache_lock = threading.Lock()
        self.sid = "network-" + digest(self.namespace)
        if owner.binding and owner.binding["session_id"] != self.sid:
            previous = owner.service.status(owner.binding["session_id"])
            if previous["status"] != "OFF":
                raise RuntimeError("close_local_session_before_network_start")
        owner.start(self.sid, "network-" + digest(self.namespace), str(owner.root), client="network", build="v1")
        self.db = owner.service.db
        from . import fact_origins

        with self.db:
            fact_origins.initialize(self.db)
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS network_publications ("
                "operation TEXT PRIMARY KEY, task TEXT UNIQUE NOT NULL, "
                "request_hash TEXT NOT NULL, receipt TEXT)"
            )
        self.release_expired_reads()

    def release_expired_reads(self) -> list[str]:
        """Close abandoned reads without adjudicating any report or task outcome."""
        if direct := self.owner.direct:
            with self.owner._lock, self.owner.service.journal.transaction():
                return [
                    row[0]
                    for row in self.db.execute(
                        """UPDATE fa_tasks AS t SET state='closed' FROM standalone_task_limits AS l
                           WHERE t.lane=? AND t.sid=? AND t.state='running' AND l.deadline<=?
                           AND l.task_key=t.task_key AND l.session_id=t.sid RETURNING t.task_key""",
                        (direct.lane, self.sid, time.time()),
                    ).fetchall()
                ]
        if self.db.execute("SELECT 1 FROM blocking_stages LIMIT 1").fetchone():
            return []
        keys = self.db.execute(
            """SELECT t.task_key FROM tasks t JOIN standalone_task_limits l
               ON l.task_key=t.task_key AND l.session_id=t.session_id
               WHERE t.session_id=? AND t.state='running' AND l.deadline<=?
               AND NOT EXISTS (SELECT 1 FROM network_publications p WHERE p.task=t.task_key)""",
            (self.sid, time.time()),
        ).fetchall()
        released = []
        for (key,) in keys:
            self._close(key, "network_deadline_elapsed")
            released.append(key)
        return released

    def cached_receipt(self, fingerprint: str, request: dict) -> dict | None:
        """Fast path for immutable replies. Re-check grants even for cache hits."""
        if request.get("action") != "receipt" or set(request) != {"action", "namespace", "operation"} or request["namespace"] != self.namespace:
            return None
        principal = authorize(self.grants_path, fingerprint, self.namespace, "publish")
        op = digest([[self.namespace, *principal], _label(request["operation"])])
        if self.owner.direct:
            with self.owner._lock:
                receipt = self.owner.direct.receipt(op)
                if principal != authorize(self.grants_path, fingerprint, self.namespace, "publish"):
                    raise RequestError(403, "access_denied")
                return receipt
        with self._cache_lock:
            body = self._committed.get(op)
        if body is not None:
            return json.loads(body)
        # A miss after restart or eviction must not queue behind a query
        # holding dispatch_lock while it waits on the ordinary database pool.
        with self.db.receipt_snapshot() as snapshot:
            receipt = self._stored_receipt(snapshot, op)
        if receipt is None:
            return None
        if principal != authorize(self.grants_path, fingerprint, self.namespace, "publish"):
            raise RequestError(403, "access_denied")
        return self._remember(op, receipt)

    def _stored_receipt(self, snapshot: PgConnection, op: str) -> dict | None:
        """Only terminal, committed evidence is eligible for read-only replay."""
        from ..storage.session_integrity import verify_chain

        row = snapshot.execute("SELECT task,request_hash,receipt FROM network_publications WHERE operation=?", (op,)).fetchone()
        if row is None:
            raise RequestError(404, "operation_not_found")
        if row["receipt"] is None:
            return None  # The serialized owner alone may reconcile an interrupted publication.
        key = row["task"]
        core = self.owner.service.journal.core_schema
        task_row = snapshot.execute(
            "SELECT t.body,t.state FROM tasks t JOIN sessions s ON s.id=t.session_id WHERE s.id=? AND s.state!='OFF' AND t.task_key=?",
            (self.sid, key),
        ).fetchone()
        if not task_row:
            raise RequestError(409, "report_recovery_conflict")
        task = json.loads(task_row[0]) | {"state": task_row[1]}
        head = snapshot.execute(f"""SELECT value FROM "{core}".meta WHERE key='owner_journal_head'""").fetchone()
        if not head or verify_chain(snapshot)["last_chain"] != head[0]:
            raise RequestError(409, "journal_recovery_conflict")
        link = snapshot.execute(f'SELECT 1 FROM "{core}".tasks WHERE id=? AND agent_id=?', (task["task_id"], task["agent_id"])).fetchone()
        if not link:
            raise RequestError(409, "report_recovery_conflict")
        receipt = json.loads(row["receipt"])
        if receipt == {"state": "expired", "admitted": [], "publication_dispatched": False}:
            interrupted = snapshot.execute(
                "SELECT 1 FROM standalone_task_interrupts WHERE session_id=? AND task_key=? AND reason='remote_report_expired'", (self.sid, key)
            ).fetchone()
            if not interrupted or task["state"] != "interrupted" or task.get("report"):
                raise RequestError(409, "report_recovery_conflict")
            return receipt
        report = task.get("report")
        if not report:
            raise RequestError(409, "report_recovery_conflict")
        self._verify_report(snapshot, op, key, report, row["request_hash"])
        scope = digest([self.namespace, self.sid, key])
        reason = task.get("closed_without_learning")
        if reason:
            expected = {"state": "held", "admitted": [], "reason": reason}
            event_id, kind, event_body = "neutral:" + scope, "closed_without_learning", {"reason": reason}
            if reason in ("token_limit", "call_limit"):
                oid = "autonomy-publish:" + scope
                proof = snapshot.execute(f'SELECT proof FROM "{core}".publication_holds WHERE operation_id=?', (oid,)).fetchone()
                stage = snapshot.execute("SELECT state,payload_hash FROM stages WHERE id=?", (oid,)).fetchone()
                if not proof or not stage or stage[0] != "not_dispatched" or stage[1] != digest(report):
                    raise RequestError(409, "publication_hold_conflict")
                event_id, kind, event_body = "hold:" + oid, "publication_held", json.loads(proof[0])
                if event_body.get("reason") != reason or event_body.get("operation_id") != oid or event_body.get("publication_calls") != 0:
                    raise RequestError(409, "publication_hold_conflict")
        else:
            event_id, kind = "autonomy-publish:" + scope, "FA_publication"
            stage = snapshot.execute("SELECT * FROM stages WHERE id=?", (event_id,)).fetchone()
            if task["state"] != "published" or not stage or stage["state"] != "complete" or stage["payload_hash"] != digest(report):
                raise RequestError(409, "publication_recovery_conflict")
            native = snapshot.execute(f'SELECT * FROM "{core}".operations WHERE id=?', (event_id,)).fetchone()
            publication = checked_publication(task, report, stage, native)
            if not native or not publication or task.get("publication") != publication:
                raise RequestError(409, "publication_recovery_conflict")
            expected = _publication_receipt(publication, report["experience_candidates"], json.loads(native["data"]).get("candidates", []))
            event_body = publication
        event = snapshot.execute(
            "SELECT digest FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind=?", (event_id, self.sid, key, kind)
        ).fetchone()
        self._attach_fa_decisions(snapshot, key, op, expected)
        if not event or event[0] != digest(event_body) or digest(receipt) != digest(expected):
            raise RequestError(409, "publication_recovery_conflict")
        return expected

    def _attach_fa_decisions(self, conn: PgConnection, key: str, op: str, receipt: dict) -> None:
        """Recover the public decisions, never the private basis or a different task's interview."""
        row = conn.execute(
            "SELECT body,digest FROM events WHERE session_id=? AND task_key=? AND kind='experience_review' ORDER BY seq DESC LIMIT 1", (self.sid, key)
        ).fetchone()
        if not row:
            return
        event = json.loads(row[0])
        if digest(event) != row[1]:
            raise RequestError(409, "experience_history_mismatch")
        choices = event["review"].get("final_decisions")
        if choices and event["event"] == "net-report:" + op:
            receipt["fa_decisions"] = choices

    def _verify_report(self, conn: PgConnection, op: str, key: str, report: dict, request_hash: str) -> None:
        """Verify the exact task, payload and event for both read and recovery paths."""
        payload = {k: report[k] for k in ("outcome", "journal", "result", "experience_candidates")}
        if report.get("application_reports"):
            payload["application_reports"] = report["application_reports"]
        event = conn.execute(
            "SELECT digest FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='task_result'", ("net-report:" + op, self.sid, key)
        ).fetchone()
        if not event or event[0] != digest(report) or request_hash != digest([key, payload]):
            raise RequestError(409, "report_recovery_conflict")

    def _remember(self, op: str, receipt: dict) -> dict:
        with self._cache_lock:
            if len(self._committed) >= 1024 and op not in self._committed:
                self._committed.pop(next(iter(self._committed)))
            self._committed[op] = json.dumps(receipt)
        return receipt

    def _expired(self, key: str) -> bool:
        row = self.db.execute("SELECT deadline FROM standalone_task_limits WHERE session_id=? AND task_key=?", (self.sid, key)).fetchone()
        return bool(row and row[0] <= time.time())

    def _close(self, key: str, reason: str) -> dict:
        task = self.owner.service.session_task(self.sid, key)
        if task.get("report") or self.db.execute("SELECT 1 FROM network_publications WHERE task=? AND receipt IS NULL", (key,)).fetchone():
            raise RequestError(409, "report_already_reserved")
        if task["state"] != "interrupted":
            self.owner.interrupt_task(key, reason)
        event = self.db.execute(
            "SELECT chain FROM events WHERE session_id=? AND task_key=? AND kind='interrupted' ORDER BY seq LIMIT 1", (self.sid, key)
        ).fetchone()
        if not event:
            raise RequestError(409, "close_requires_reconciliation")
        return {"state": "closed", "receipt": event[0], "learning": False, "assessed": False}

    def work_order(self, fingerprint: str, *, session: str, task: str, fields: dict, values: object, details: str = "") -> Callable[..., dict]:
        """Bind one trusted host contract to an authenticated task, across every dispatch.

        Invoke the returned callable with ("open", deadline=..., class_hint=...),
        then ("query", ...), ("report", ...) etc. There is no client override for
        a contract or a memory policy. The host still has to observe real inputs.
        """
        from ..experience.work_order import WorkContract, WorkOrder, owner_request

        order = WorkOrder.from_fields(fields)
        if not isinstance(order, WorkContract):
            raise ValueError("expected_work_order_v2")
        text = order.bind(values, details)
        namespace = self.namespace
        session, task = _label(session), _label(task)

        def send(action: str, **payload: object) -> dict:
            if action not in {"open", "query", "observation", "clarify_address", "retry_encoding", "answer_clarification", "report", "close"}:
                raise RequestError(400, "invalid_order_action")
            if {"namespace", "session", "task", "text"} & payload.keys():
                raise RequestError(400, "work_order_identity_is_fixed")
            if action == "open":
                payload["text"] = text
            with owner_request(text, order=order):
                return self.dispatch(fingerprint, dict(action=action, namespace=namespace, session=session, task=task, **payload))

        return send

    def dispatch(self, fingerprint: str, request: dict, *, expected_reader: tuple[str, ...] | None = None) -> dict:
        """Authorize and route a network operation using the authenticated certificate fingerprint."""
        from .fact_sharing import dispatch_scope
        from ..core.decision_policy import decision_mode

        from contextlib import nullcontext

        with self.owner._lock:
            sharing = nullcontext() if self.owner.direct else dispatch_scope(self, fingerprint, request)
            with decision_mode(self.owner.memory_mode), sharing:
                return NetworkOwner._dispatch(self, fingerprint, request, expected_reader=expected_reader)

    def _dispatch(self, fingerprint: str, request: dict, *, expected_reader: tuple[str, ...] | None = None) -> dict:
        if not isinstance(request, dict):
            raise RequestError(400, "invalid_request")
        action, namespace = request.get("action"), request.get("namespace")
        if not isinstance(namespace, str):
            raise RequestError(403, "access_denied")
        if not isinstance(action, str) or action not in _FIELDS:
            raise RequestError(400, "invalid_action")
        if action == "query" and type(request.get("guidance", False)) is not bool:
            raise RequestError(400, "invalid_guidance")
        guided = action == "clarify_address" or (action == "query" and request.get("guidance") is True)
        permission = "guidance" if guided else _PERMISSIONS[action]
        principal = authorize(self.grants_path, fingerprint, namespace, permission)
        if expected_reader is not None and (action != "query" or tuple(principal) != expected_reader):
            raise RequestError(403, "access_denied")
        if self.namespace != namespace:
            raise RequestError(403, "access_denied")
        scope = [namespace, *principal]
        if action == "open":
            self.release_expired_reads()
        fields = {"action", "namespace"} | _FIELDS[action]
        if action in {"open", "query", "clarify_address", "retry_encoding", "answer_clarification", "report", "close", "observation"}:
            fields.update(("session", "task"))
        if request.keys() - fields:
            raise RequestError(400, "unexpected_field")
        direct = self.owner.direct
        if direct:

            def recheck() -> None:
                if principal != authorize(self.grants_path, fingerprint, namespace, permission):
                    raise RequestError(403, "access_denied")

            if action == "revoke":
                return direct.revoke(_label(request.get("artifact")), _text(request, "reason", 2000))
            if action == "receipt":
                with self.owner._lock:
                    found = direct.receipt(digest([scope, _label(request.get("operation"))]))
                if found is None:
                    raise RequestError(404, "unknown_operation")
                recheck()
                return found
            if action != "open":
                key = "net-" + digest([scope, _label(request.get("session")), _label(request.get("task"))])
                if action == "close":
                    return direct.close(key)
                if self._expired(key) and action != "report":
                    raise RequestError(410, "task_expired")
                if action == "query":
                    query = _text(request, "query", 16384, empty=True) if "query" in request else None
                    result = self.owner.query(key, budget=request.get("budget", 6000), query=query)
                    recheck()
                    return result
                if action == "answer_clarification" and direct.mode == "solo":
                    with self.owner._work(key):
                        response = direct.answer_clarification(
                            key, _label(request.get("clarification_id")), request.get("answer"), request.get("answer_kind"), recheck
                        )
                    recheck()
                    return response
                if action == "report":
                    _report_fields(request)
                    op = digest([scope, _label(request.get("operation"))])
                    with self.owner._lock:
                        existing = direct.report_receipt(key, op, request)
                        if existing is not None:
                            recheck()
                            return existing
                        if self._expired(key):
                            raise RequestError(410, "task_expired")
                        with self.owner._work(key):
                            return direct.report(key, op, request, recheck)
                raise RequestError(400, "not_available_in_fa_mode")
        if action == "revoke":
            from ..experience import memory

            ref = _label(request.get("artifact"))
            memory.revoke(ref, _text(request, "reason", 2000))
            return {"revoked": ref}
        if action in {"report", "receipt"}:
            op = digest([scope, _label(request.get("operation"))])
        if action == "receipt":
            return self._receipt(op)
        task = "net-" + digest([scope, _label(request.get("session")), _label(request.get("task"))])
        # These paths can return a replay, close a task or process evidence before
        # entering the session's normal work guard. Check the original binding first.
        if action in {"report", "observation", "close", "answer_clarification", "clarify_address"}:
            from . import order_binding

            order_binding.check(self.owner, task)
        if action == "close":
            return self._close(task, "remote_read_closed")
        if action == "observation":
            signed = request.get("signed")
            body = signed.get("body") if isinstance(signed, dict) else None
            if (
                not isinstance(signed, dict)
                or not isinstance(body, dict)
                or body.get("task_key") != task
                or body.get("session_id") != self.sid
                or body.get("namespace") != self.namespace
                or not isinstance(body.get("observation"), dict)
                or body["observation"].get("event") != "tool_result"
            ):
                raise RequestError(400, "invalid_signed_observation")
            return self.owner.accept_host_event(signed)
        if action in {"query", "clarify_address", "retry_encoding", "answer_clarification"} and self._expired(task):
            raise RequestError(410, "task_expired")
        if action == "open":
            deadline = request.get("deadline")
            if not isinstance(deadline, (int, float)) or isinstance(deadline, bool):
                raise RequestError(400, "invalid_deadline")
            collect = self.owner.config.get("collect_experience", True)
            if collect:
                try:
                    authorize(self.grants_path, fingerprint, self.namespace, "publish")
                except RequestError:
                    collect = False
            result = self.owner.open_task(
                task,
                _text(request, "text", 65536),
                deadline=deadline,
                collect_experience=collect,
                class_hint=_text(request, "class_hint", 120, empty=True) if "class_hint" in request else "",
                done_criteria=_text(request, "done_criteria", 8192, empty=True) if "done_criteria" in request else "",
            )
            return {
                "state": "opened",
                "task_id": result["task_id"],
                "agent_id": result["agent_id"],
                "experience_request": result.get("experience_request", {}),
                "observation_scope": {"namespace": self.namespace, "session_id": self.sid, "task_key": task},
            }
        if action == "clarify_address":
            from . import network_guidance

            with self.owner._lock:
                response = network_guidance.resume(self, task, request, digest([fingerprint, principal]))
                if principal != authorize(self.grants_path, fingerprint, namespace, permission):
                    raise RequestError(403, "access_denied")
                return response
        if action == "answer_clarification":
            from ..core.decision_policy import answer_kind
            from .fact_recall import resume

            cid = _label(request.get("clarification_id"))
            if cid.startswith("fa-read-"):
                from . import read_dialogue

                with self.owner._lock:
                    context = read_dialogue.lookup(self.owner, task, cid)
                    bound = self.db.execute(
                        "SELECT 1 FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='fa_read_guidance'",
                        ("fa-guidance:" + digest([cid, fingerprint, principal]), self.sid, task),
                    ).fetchone()
                    if bound:
                        permission = "guidance"
                        if principal != authorize(self.grants_path, fingerprint, namespace, permission):
                            raise RequestError(403, "access_denied")
                        context["guidance"] = digest([fingerprint, principal])
                    result = self.owner.answer_clarification(task, clarification_id=cid, answer=request.get("answer"), answer_kind=request.get("answer_kind"))
                    response = self._validated_delivery(task, result, **context)
                    if bound and response.get("state") == "clarification_required":
                        self._bind_question(task, response, fingerprint, principal)
                if principal != authorize(self.grants_path, fingerprint, namespace, permission):
                    raise RequestError(403, "access_denied")
                return response
            kind = request.get("answer_kind")
            if "answer" not in request and kind in ("unknown", "decline"):
                answer = kind
            else:
                answer = _text(request, "answer", 240)
            if "answer_kind" in request and kind != answer_kind(answer):
                raise RequestError(400, "inconsistent_answer_kind")
            response = resume(self, task, _label(request.get("clarification_id")), answer)
            if principal != authorize(self.grants_path, fingerprint, namespace, "read"):
                raise RequestError(403, "access_denied")
            return self._delivery_verdict(response)
        if action == "retry_encoding":
            if self.owner.service is None:
                raise RuntimeError("standalone_session_not_started")
            result = self.owner.retry_encoding(task, recovery_id=_label(request.get("recovery_id")))
            return self._validated_delivery(task, result)
        if action == "query":
            budget = request.get("budget", 6000)
            if type(budget) is not int or not 1 <= budget <= 65536:
                raise RequestError(400, "invalid_budget")
            query = _text(request, "query", 16384, empty=True) if "query" in request else None
            # Canonicalize before the borrow is pinned, so a clarification can resume
            # the very same snapshot. A different question cannot inherit that intent.
            if query is not None and (not query.strip() or query == self.owner.service.session_task(self.sid, task)["envelope"]["text"]):
                query = None
            with self.owner._lock:
                result = self.owner.query(task, query=query, budget=budget)
                if guided and result.get("state") == "clarification_required":
                    self._bind_question(task, result, fingerprint, principal)
                response = self._validated_delivery(task, result, budget=budget, query=query, guidance=digest([fingerprint, principal]) if guided else "")
            if principal != authorize(self.grants_path, fingerprint, namespace, permission):
                raise RequestError(403, "access_denied")
            return response
        return self._report(op, task, request, grant=digest([fingerprint, principal]))

    def _bind_question(self, task: str, result: dict, fingerprint: str, principal: list[str]) -> None:
        cid = result["clarification_id"]
        eid = "fa-guidance:" + digest([cid, fingerprint, principal])
        self.owner.service._event(eid, self.sid, task, "fa_read_guidance", dict(clarification_id=cid))

    def _validated_delivery(self, task: str, result: dict, *, budget: int | None = None, query: str | None = None, guidance: str = "") -> dict:
        if result.get("state") in {"clarification_required", "declined", "cancelled"}:
            if self._expired(task):
                raise RequestError(410, "task_expired")
            return result
        saved = self.owner.service.session_task(self.sid, task)
        from . import network_guidance

        pending = bool(guidance and network_guidance.pending(saved, result))
        reply = self._delivery(result, saved["situation"], guidance=pending)
        if result.get("review_candidates"):
            reply["review_candidates"] = result["review_candidates"]
        if result.get("fa_read"):
            reply["fa_read"] = result["fa_read"]
        if not pending and budget is not None and self.owner.config.get("recall_advice") is True and not reply["artifacts"]:
            from .recall_advice import recall

            from ..core.read_policy import single_read
            from ..core.read_paraphrase import is_semantic
            from .fact_recall import enrich, deny

            reply["advisories"] = (
                [] if single_read(saved["situation"]) or is_semantic(saved["situation"]) else recall(self, task, saved, {**result, **reply}, budget, query)
            )
            if not reply["advisories"] and query is None:
                enrich(self, task, saved, result, reply, budget)
            elif not reply["advisories"] and query is not None:
                reply.update(fact_status="restricted", fact_reason="new_question_requires_new_task")
                deny(reply, "new_question_requires_new_task")
            if reply["advisories"]:
                reply["ready_to_execute"] = False
                reply["complete_for_known_graph"] = False
        if guidance:
            network_guidance.attach(self, task, saved, result, reply, guidance)
        if self._expired(task):
            self._close(task, "expired_before_network_delivery")
            raise RequestError(410, "task_expired")
        return self._delivery_verdict(reply)

    @staticmethod
    def _delivery_verdict(reply: dict) -> dict:
        """State whether experience was actually returned, after final filtering."""
        from ..core.decision_policy import is_strict

        if not is_strict() or reply.get("clarification") or reply.get("encoding_recovery") or reply.get("availability", {}).get("status") == "unavailable":
            return reply
        return dict(reply, delivery_decision="yes" if reply.get("artifacts") or reply.get("advisories") else "no")

    @staticmethod
    def _delivery(result: dict, situation: dict, *, guidance: bool = False) -> dict:
        from ..experience import beacon_slice, borrows
        from ..storage import database as db

        bid = result["borrow_id"]
        trace = result.get("selection_trace") or {}
        fallback = any(card.get("via") == "резерв-bm25" for card in result.get("artifacts", []))
        response = {
            "borrow_id": bid,
            "fallback": fallback,
            "complete_for_known_graph": not fallback and trace.get("complete_for_known_graph") is True,
            "missing_coverage": trace.get("missing_coverage", []),
            "practice_protocol": result.get("practice_protocol", "addressed-v1"),
        }
        if result.get("application_templates"):
            response["application_templates"] = result["application_templates"]
        if "encoding_recovery" in result:
            response["encoding_recovery"] = result["encoding_recovery"]
        if "task_fact_verification" in result:
            response["task_fact_verification"] = result["task_fact_verification"]
        if result.get("availability", {}).get("status") == "unavailable" and not result["artifacts"]:
            return {**response, "availability": result["availability"], "artifacts": []}
        with db.atomic():
            lease = db.network_owner_records().active_lease(bid)
            if not lease or lease["closed_at"] is not None or lease["expires_at"] <= time.time():
                raise RequestError(409, "borrow_no_longer_valid")
            if not result["artifacts"] and not guidance:
                return {**response, "artifacts": []}
            from ..experience import trajectory

            try:
                checked = {a["id"]: a for a in borrows.execution_artifacts(bid, facts=situation.get("facts"))}
                response["execution_plan"] = trajectory.delivery_plan(bid)
            except ValueError as exc:
                raise RequestError(409, "borrow_no_longer_valid") from exc
            # A prior selection is historical evidence. Reapply the native admission,
            # provenance, runtime requirements and dependency/relationship selection.
            original = borrows.delivery_receipt(bid)
            selection = original["request"]
            snapshot = selection.get("refresh_snapshot") or {}
            trace_now: dict = {}
            live = beacon_slice.slice_for(
                selection["class_key"],
                trace=trace_now if guidance else None,
                situation=situation,
                budget=selection["budget"],
                kinds=selection["kinds"],
                query=selection["query"],
                agent_env=lease["env"],
                agent_id=lease["agent_id"],
                query_enabled=selection["query_enabled"],
                eligible_versions=snapshot.get("versions", selection.get("eligible_versions")),
                weight_snapshot=snapshot.get("weights"),
                ranking_snapshot=snapshot.get("ranking"),
                address_revision=original["payload"]["selection_trace"].get("address_revision", "") if snapshot else None,
            )
            if guidance:
                from .network_guidance import check_live

                check_live(result, trace_now, snapshot)
                if not result["artifacts"]:
                    response.pop("execution_plan", None)
                    return {**response, "artifacts": []}
            live_versions = {(a["id"], a["version"]) for a in live}
            cards = []
            for selected in result["artifacts"]:
                aid = selected["id"]
                if aid not in checked or selected["version"] != checked[aid]["version"] or (aid, selected["version"]) not in live_versions:
                    raise RequestError(409, "borrow_no_longer_valid")
                fields = ("id", "version", "kind", "title", "body", "preconditions", "warning", "via", "content_sha256")
                card = checked[aid]
                cards.append(dict({k: card[k] for k in fields if k in card}, origin_mode="bastion"))
            order = {step["artifact_id"]: i for i, step in enumerate(response["execution_plan"]["steps"])}
            if {card["id"] for card in cards} != set(order):
                raise RequestError(409, "delivery_revision_changed")
            cards.sort(key=lambda card: order[card["id"]])
        return {**response, "artifacts": cards}

    def _receipt(self, op: str) -> dict:
        from ..experience import operations

        row = self.db.execute("SELECT task,receipt,request_hash FROM network_publications WHERE operation=?", (op,)).fetchone()
        if row is None:
            raise RequestError(404, "operation_not_found")
        if row["receipt"] and json.loads(row["receipt"]).get("state") == "expired":
            return self._remember(op, json.loads(row["receipt"]))
        # A crash can separate a native publication commit from the response journal.
        # Only reconcile settled native evidence, never dispatch a second publication.
        task = self.owner.service.session_task(self.sid, row["task"])
        report = task.get("report")
        if not report:
            if self._expired(row["task"]) and self._not_sent(row["task"], task):
                return self._expire_reservation(op, row["task"])
            return {"state": "unresolved", "admitted": [], "owner_review_required": True}
        self._verify_report(self.db, op, row["task"], report, row["request_hash"])
        if report["outcome"] in {"unknown", "interrupted"} or task.get("closed_without_learning"):
            self.owner.complete_without_learning(row["task"], "unassessed_outcome")
            receipt: dict = {"state": "held", "admitted": [], "reason": task.get("closed_without_learning") or "unassessed_outcome"}
        else:
            oid = "autonomy-publish:" + digest([self.namespace, self.sid, row["task"]])
            publication = reconcile_publication(self.owner.service, self.sid, row["task"])
            if not isinstance(publication, dict):
                return {"state": "unresolved", "admitted": []}
            receipt = _publication_receipt(publication, report["experience_candidates"], operations.data(oid).get("candidates", []))
        self._attach_fa_decisions(self.db, row["task"], op, receipt)
        with self.owner.service.journal.transaction():
            self.db.execute("UPDATE network_publications SET receipt=? WHERE operation=?", (json.dumps(receipt), op))
        return self._remember(op, receipt)

    def _not_sent(self, key: str, task: dict) -> bool:
        from ..storage import database as db

        oid = "autonomy-publish:" + digest([self.namespace, self.sid, key])
        if self.db.execute("SELECT 1 FROM stages WHERE id=?", (oid,)).fetchone() or task.get("publication"):
            return False
        return db.network_owner_records().publication_untouched(oid, task["task_id"], task["borrow_id"])

    def _expire_reservation(self, op: str, key: str) -> dict:
        receipt = {"state": "expired", "admitted": [], "publication_dispatched": False}
        with self.owner.service.journal.transaction():
            self.owner.interrupt_task(key, "remote_report_expired")
            self.db.execute("UPDATE network_publications SET receipt=? WHERE operation=? AND task=?", (json.dumps(receipt), op, key))
        return self._remember(op, receipt)

    def resume_reserved(self, operation_hash: str, payload: dict, *, owner_key_file: str | Path) -> dict:
        """Local owner only. A reserved report is never submitted by a remote retry."""
        from .host_signing import owner_key_matches
        from .owner_lifecycle import lease_active

        if not owner_key_matches(self.owner.host_key_path, owner_key_file):
            raise PermissionError("owner_credential_invalid")
        with self.owner._lock:
            self.owner.service.verify_journal()
            row = self.db.execute("SELECT task,request_hash,receipt FROM network_publications WHERE operation=?", (operation_hash,)).fetchone()
            if not row or row["request_hash"] != digest([row["task"], payload]):
                raise ValueError("reserved_report_mismatch")
            key = row["task"]
            task = self.owner.service.session_task(self.sid, key)
            if row["receipt"] or not self._not_sent(key, task):
                return self._receipt(operation_hash)
            if self._expired(key) or not lease_active(task):
                return self._expire_reservation(operation_hash, key)
            self.owner.submit_report(key, event_id="net-report:" + operation_hash, **payload)
            return self._receipt(operation_hash)

    def _valid_grant(self, grant: str) -> bool:
        try:
            clients = json.loads(Path(self.grants_path).read_text("utf-8"))["clients"]
            for fingerprint in clients:
                try:
                    principal = authorize(self.grants_path, fingerprint, self.namespace, "publish")
                    if digest([fingerprint, principal]) == grant and principal == authorize(self.grants_path, fingerprint, self.namespace, "read"):
                        return True
                except RequestError:
                    continue
        except (KeyError, TypeError, ValueError, OSError):
            return False
        return False

    def _recheck_fact(self, key: str, event: dict, statement: str, quote: str) -> dict:
        from . import fact_origins
        from .owner_lifecycle import lease_active

        meta = event["fact_owner"]
        if not self._valid_grant(meta["grant"]):
            return dict(state="access_denied", admitted=[])
        task = self.owner.service.session_task(self.sid, key)
        if task.get("report") or task["task_id"] != meta["task_id"] or self._expired(key) or not lease_active(task):
            return dict(state="resubmission_required", admitted=[])
        if self.db.execute("SELECT 1 FROM network_publications WHERE task=?", (key,)).fetchone():
            return dict(state="already_reserved", admitted=[])
        origins = fact_origins.for_statement(self, statement, quote)
        pin = digest(origins)
        if not origins or pin == meta["evidence_pins"].get("0"):
            return dict(state="unchanged", admitted=[])
        self.owner.service.verify_journal()
        operation = event["event"].removeprefix("net-report:")
        request = dict(event["draft"], clarification_id=event["review"]["review_sha256"])
        return self._report(operation, key, request, grant=meta["grant"], refresh=pin)

    def _report(self, op: str, task: str, request: dict, *, grant: str = "", refresh: str = "") -> dict:
        payload = _report_fields(request)
        from .experience_dialogue import assess
        from ..core.decision_policy import neutral_answer

        if "clarification_answer" in request and (
            not neutral_answer(request["clarification_answer"]) or not request.get("clarification_id") or not request.get("positive_experience")
        ):
            raise RequestError(400, "invalid_clarification_answer")
        from .fact_context import visible_facts, research
        from ..core import worker_report

        native = self.owner.service.session_task(self.sid, task)
        if "positive_experience" in request and ("experience_candidates" in request or not isinstance(request["positive_experience"], dict)):
            raise RequestError(400, "experience_inputs_conflict")
        if "experience_candidates" in request and not isinstance(request["experience_candidates"], list):
            raise RequestError(400, "invalid_experience_candidates")
        if self._expired(task) and not native.get("report"):
            if native["state"] in {"running", "recovery_required"}:
                self._close(task, "remote_report_expired")
            raise RequestError(410, "task_expired")
        if not native.get("borrow_id") and not native.get("report"):
            raise RequestError(409, "open_and_query_required")
        from contextlib import nullcontext

        try:
            with (
                self.owner._work(task) if not native.get("report") else nullcontext(),
                worker_report.unbounded() if self.owner.config.get("unbounded_lessons") else nullcontext(),
            ):
                candidates, pending = assess(
                    self.owner,
                    task,
                    native,
                    "net-report:" + op,
                    outcome=payload["outcome"],
                    result=payload["result"],
                    journal=payload["journal"],
                    positive_experience=request.get("positive_experience"),
                    experience_candidates=request.get("experience_candidates"),
                    clarification_id=request.get("clarification_id"),
                    no_additional_input="clarification_answer" in request,
                    lookup=lambda statement: visible_facts(self, task, native, statement),
                    research=lambda item, peers: research(self, task, native, item, peers),
                    grant=grant if not request.get("application_reports") and request.get("practice_protocol", "addressed-v1") == "addressed-v1" else "",
                    refresh=refresh,
                )
                if pending is not None:
                    return dict(pending)
                candidates = candidates or []
                if worker_report.too_many(candidates) or any(not isinstance(s, str) or not s.strip() or len(s) > 65536 for s in candidates):
                    raise RequestError(400, "invalid_experience_candidates")
        except ValueError as exc:
            raise RequestError(400, str(exc)) from exc
        if refresh and not self._valid_grant(grant):
            raise RequestError(403, "access_denied")
        payload["experience_candidates"] = candidates
        applications = request.get("application_reports", [])
        if not isinstance(applications, list) or request.get("practice_protocol", "addressed-v1") != "addressed-v1":
            raise RequestError(400, "invalid_application_report_protocol")
        if applications:
            payload["application_reports"] = applications
        from .autonomy import cleaned

        payload = cleaned(payload)
        body_hash = digest([task, payload])
        previous = self.db.execute("SELECT operation, request_hash FROM network_publications WHERE operation=? OR task=?", (op, task)).fetchall()
        if previous:
            if len(previous) != 1 or tuple(previous[0]) != (op, body_hash):
                raise RequestError(409, "operation_conflict")
            return self._receipt(op)
        native = self.owner.service.session_task(self.sid, task)
        if self._expired(task):
            if native["state"] in {"running", "recovery_required"}:
                self._close(task, "remote_report_expired")
            raise RequestError(410, "task_expired")
        if not native.get("borrow_id") or native["state"] not in {"running", "recovery_required"}:
            raise RequestError(409, "open_and_query_required")
        if applications:
            from ..experience import practice

            practice.validate_reports(
                payload["application_reports"], native["slice"]["artifacts"], captured=self.owner.service._practice_journal(self.sid, task)
            )
        with self.owner.service.journal.transaction():
            self.db.execute("INSERT INTO network_publications VALUES(?,?,?,NULL)", (op, task, body_hash))
        try:
            self.owner.submit_report(task, event_id="net-report:" + op, **payload)
        except RuntimeError as err:
            if str(err) != "standalone_task_cancelled_or_expired" or not self._expired(task):
                raise
        return self._receipt(op)
