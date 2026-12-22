"""Owner disposition for an interrupted report whose candidates had no effects."""

from era.hosts.autonomy import AutonomyService
from pathlib import Path
import hashlib
import json

from era.storage import database as db
from era.experience import operations
from era.hosts.autonomy import cleaned, digest
from era.hosts.host_signing import owner_key_matches
from era.storage.pg import PgConnection


def _require(condition: object) -> None:
    if not condition:
        raise ValueError("publication_hold_evidence_incomplete")


def _check_unadmitted(c: PgConnection, slots: list[dict], task_id: str, agent_id: str) -> list[str]:
    """Verify staged members, including earlier builds that persisted panel results early."""
    from era.foundation import config
    from era.experience import judges

    listed = [s["artifact_id"] for s in slots if "artifact_id" in s]
    proposed = c.execute(
        "SELECT id,status,retired,author_id,version,xmin::text AS epoch FROM artifacts WHERE source_task_id=? ORDER BY id FOR UPDATE",
        (task_id,),
    ).fetchall()
    members = {row["id"]: row for row in proposed}
    _require(sorted(members) == sorted(listed))
    for slot in slots:
        aid = slot.get("artifact_id")
        if not aid:
            _require(not ({"panel", "judgments", "candidate_epoch"} & slot.keys()))
            continue
        member = members[aid]
        _require(member["status"] == config.ST_NEW and not member["retired"] and member["author_id"] == agent_id)
        _require(member["version"] == 1 and isinstance(slot.get("spec"), dict))
        # A partial group must never release the owner if there is evidence of
        # circulation, graph changes or application of one of the drafts.
        _require(
            not c.execute(
                """SELECT 1 WHERE EXISTS(SELECT 1 FROM artifact_relations WHERE src=? OR dst=?)
            OR EXISTS(SELECT 1 FROM applications WHERE artifact_id=?)
            OR EXISTS(SELECT 1 FROM application_reports WHERE artifact_id=?)
            OR EXISTS(SELECT 1 FROM artifacts WHERE supersedes=?)
            OR EXISTS(SELECT 1 FROM borrows b WHERE b.artifact_ids::jsonb @> jsonb_build_array(jsonb_build_object('id',?::text)))""",
                (aid, aid, aid, aid, aid, aid),
            ).fetchone()
        )
        judge = db.judge_records()
        if "panel" not in slot:
            _require(not judge.has_judgments(aid) and not judge.has_verdict(aid))
            if "candidate_epoch" in slot or "judgments" in slot:
                _require(member["epoch"] == slot.get("candidate_epoch"))
            continue
        panel = slot["panel"]
        _require(isinstance(panel, dict) and panel.get("artifact_id") == aid and panel.get("publication_epoch") == member["epoch"])
        _require(isinstance(slot.get("judgments"), list) and len(slot["judgments"]) == 3 and panel.get("verdicts") == slot["judgments"])
        receipts = judge.verdict_pair(aid)
        _require(len(receipts) == 1 and len(judge.recorded_votes(aid)) == 3)
        receipt = json.loads(receipts[0]["detail"])
        _require(receipt.get("publication_delta") == 0 and not receipt.get("version_review") and not receipt.get("relations"))
        # The receipt above is mandatory. With a recorded receipt apply_panel
        # validates the persisted votes without requesting or writing new ones.
        replay = judges.apply_panel(aid, slot["judgments"], reward_author=False)
        _require(replay.get("replayed") is True and all(panel.get(k) == replay[k] for k in ("artifact_id", "status", "votes_accept", "verdicts")))
    return listed


def _proof(c: PgConnection, oid: str, task: dict, sid: str, stage_hash: str) -> dict:
    """Inspect the report and its side effects while holding the core write transaction."""
    row = c.execute("SELECT * FROM operations WHERE id=? FOR UPDATE", (oid,)).fetchone()
    task_id, agent_id, borrow_id = (task[k] for k in ("task_id", "agent_id", "borrow_id"))
    if not row or (row["kind"], row["logical_key"], row["state"], row["stage"]) != ("report", "report:" + task_id, "failed", "interrupted"):
        raise ValueError("publication_hold_evidence_incomplete")
    payload = json.loads(row["payload"])
    report = task["report"]
    _require(hashlib.sha256(row["payload"].encode()).hexdigest() == row["payload_hash"])
    _require(
        payload.get("task_id") == task_id
        and payload.get("agent_id") == agent_id
        and payload.get("beacon_delivery", {}).get("borrow_id") == borrow_id
        and payload.get("learn") is True
        and payload.get("new_experience") == ""
        and payload.get("new_experiences") == operations.safe(report["experience_candidates"])
        and payload.get("journal") == operations.safe(report["journal"])
        and payload.get("result") == operations.safe(report["result"])
    )
    _require(json.loads(row["result"]) == {} and json.loads(row["error"]).get("retryable") is True)
    data = json.loads(row["data"])
    from era.core.worker_report import normalize_lessons

    expected = normalize_lessons(operations.safe(normalize_lessons(report["experience_candidates"])))
    _require(
        set(data) == {"received", "learn", "verification", "promoted", "candidates", "usage"}
        and data["received"] is True
        and data["learn"] is True
        and data["promoted"] is True
        and isinstance(data["candidates"], list)
        and len(data["candidates"]) == len(expected)
        and data["candidates"]
        and all(
            isinstance(slot, dict)
            and set(slot).issubset({"spec", "artifact_id", "candidate_epoch", "judgments", "panel", "document_sections", "document_admission", "skipped"})
            for slot in data["candidates"]
        )
    )
    ver = data["verification"]
    _require(
        ver.get("borrow_id") == borrow_id
        and ver.get("status") == "completed"
        and ver.get("protocol") == "addressed-v1"
        and ver.get("reason") == "no_pending_local_reports"
        and ver.get("learning_applied") is False
        and ver.get("artifact_assessments") == []
        and ver.get("verified") is None
        and not report["application_reports"]
    )
    borrow = c.execute("SELECT * FROM borrows WHERE id=? AND agent_id=? AND task_id=?", (borrow_id, agent_id, task_id)).fetchone()
    _require(borrow and borrow["closed_at"] is not None and borrow["practice_protocol"] == "addressed-v1" and json.loads(borrow["applied_ids"]) == [])
    from era.experience import borrows

    delivery = borrows.delivery_receipt(borrow_id)["payload"]
    _require(delivery["artifacts"] == task["slice"]["artifacts"])
    listed = _check_unadmitted(c, data["candidates"], task_id, agent_id)
    # Encoding may checkpoint intermediate material before a card exists.
    # Check both material tables and the zero-effect candidate checkpoints.
    side_effects = c.execute(
        """
        SELECT EXISTS(SELECT 1 FROM applications WHERE borrow_id=?)
            OR EXISTS(SELECT 1 FROM addressed_source_staging WHERE operation_id=?)
            OR EXISTS(SELECT 1 FROM addressed_experience_sources WHERE task_id=?)
            OR EXISTS(SELECT 1 FROM experience_uploads WHERE task_id=?)
            OR EXISTS(SELECT 1 FROM application_reports WHERE borrow_id=?)
            OR EXISTS(SELECT 1 FROM events WHERE ref=? AND kind='панель.репутация_отчёта')
            OR EXISTS(SELECT 1 FROM borrows b LEFT JOIN tasks t ON t.id=b.task_id AND t.agent_id=b.agent_id
                WHERE b.closed_at IS NULL AND (b.task_id=? OR t.id IS NULL))
            OR EXISTS(SELECT 1 FROM operations WHERE state='pending')
            OR EXISTS(SELECT 1 FROM llm_attempts WHERE finished_at IS NULL)
        """,
        (borrow_id, oid, task_id, task_id, borrow_id, task_id, task_id),
    ).fetchone()
    _require(side_effects is not None and not side_effects[0])
    calls = c.execute(
        """
        SELECT a.id,a.status,a.error_type,a.net_loss,a.task_id,a.finished_at,
               (e.detail::json)->>'execution_status' AS execution
          FROM llm_attempts a LEFT JOIN events e ON e.ref=a.id AND e.kind='llm.transport_meta'
         WHERE a.operation_id=?
        """,
        (oid,),
    ).fetchall()
    _require(all(call["task_id"] == task_id and call["finished_at"] is not None for call in calls))
    usage = data["usage"]
    _require(sorted(usage.get("attempt_ids", [])) == sorted(call["id"] for call in calls) and usage.get("unfinished_attempts") == 0)
    return {
        "operation_id": oid,
        "stage_hash": stage_hash,
        "report_input_sha256": row["payload_hash"],
        "checkpoint_sha256": digest(data),
        "attempt_id": calls[0]["id"] if len(calls) == 1 else None,
        "attempt_ids": usage.get("attempt_ids", []),
        "unadmitted_candidates": listed,
        "candidate_checkpoints_sha256": digest(data["candidates"]),
        "candidate_count": len(data["candidates"]),
        "unknown_execution_n": usage.get("unknown_execution_n"),
        "session_id": sid,
        "task_id": task_id,
        "borrow_id": borrow_id,
        "publication": "unknown",
        "retryable": False,
    }


def _require_untouched(c: PgConnection, oid: str, tid: str, aid: str, bid: str) -> None:
    """Require that no record, model call, closed borrow, card or application report exists for this report."""
    _require(not c.execute("SELECT 1 FROM operations WHERE id=? OR logical_key=? OR state='pending'", (oid, "report:" + tid)).fetchone())
    _require(not c.execute("SELECT 1 FROM llm_attempts WHERE operation_id=? OR finished_at IS NULL", (oid,)).fetchone())
    borrow = c.execute("SELECT task_id, agent_id, closed_at, outcome, applied_ids, practice_protocol FROM borrows WHERE id=?", (bid,)).fetchone()
    _require(borrow and tuple(borrow) == (tid, aid, None, None, "[]", "addressed-v1"))
    _require(
        not c.execute(
            """SELECT 1 FROM borrows b LEFT JOIN tasks t ON t.id=b.task_id AND t.agent_id=b.agent_id
               WHERE b.closed_at IS NULL AND b.id!=? AND (b.task_id=? OR t.id IS NULL)""",
            (bid, tid),
        ).fetchone()
    )
    _require(
        not c.execute(
            """SELECT 1 WHERE EXISTS(SELECT 1 FROM artifacts WHERE source_task_id=?)
        OR EXISTS(SELECT 1 FROM application_reports WHERE borrow_id=?)
        OR EXISTS(SELECT 1 FROM addressed_source_staging WHERE operation_id=?)
        OR EXISTS(SELECT 1 FROM experience_uploads WHERE task_id=?)
        OR EXISTS(SELECT 1 FROM addressed_experience_sources WHERE task_id=?)
        OR EXISTS(SELECT 1 FROM applications WHERE borrow_id=?)""",
            (tid, bid, oid, tid, tid, bid),
        ).fetchone()
    )


def _invalid_report_proof(c: PgConnection, oid: str, task: dict, sid: str, stage_hash: str) -> dict:
    """Recognize a legacy input validation failure that preceded every publication effect."""
    from era.experience import borrows, practice

    tid, bid, aid = (task[name] for name in ("task_id", "borrow_id", "agent_id"))
    report = task["report"]
    _require(not report["experience_candidates"] and len(report["application_reports"]) == 1)
    _require_untouched(c, oid, tid, aid, bid)

    delivered = borrows.application_delivery(bid)["artifacts"]
    original = report["application_reports"][0]
    _require(isinstance(original, dict))
    card = next((a for a in delivered if a["id"] == original.get("artifact_id")), None)
    if card is None:
        raise ValueError("publication_hold_evidence_incomplete")
    try:
        practice.validate_report(original, card)
    except practice.InvalidApplicationReport as error:
        _require(error.code == "missing_condition_id")
    else:
        _require(False)
    # Check the entire report on a disposable in-process copy. Never publish it.
    candidate = json.loads(json.dumps(original))
    for field in ("pre_observations", "post_observations"):
        for item in candidate[field]:
            if "condition_id" not in item:
                _require(set(item) == {"fact", "status", "evidence"})
                item["condition_id"] = item.pop("fact")
    practice.validate_report(candidate, card)
    return {
        "operation_id": oid,
        "stage_hash": stage_hash,
        "session_id": sid,
        "task_id": tid,
        "borrow_id": bid,
        "publication": "unknown",
        "retryable": False,
        "disposition": "invalid_before_publication",
        "report_input_sha256": digest(report),
        "validation_error": "missing_condition_id",
        "publication_calls": 0,
    }


def _unstarted_report_proof(c: PgConnection, oid: str, task: dict, sid: str, stage_hash: str) -> dict:
    """Recognize a failure that preceded every publication effect, whatever its exception class.

    Nothing was recorded in core for this report, no model call was made for it, its borrow is still open and no card,
    upload or application report exists. Such a report can be set aside without losing anything that was published.
    """
    tid, bid, aid = (task[name] for name in ("task_id", "borrow_id", "agent_id"))
    report = task["report"]
    _require(isinstance(report, dict))
    _require_untouched(c, oid, tid, aid, bid)

    return {
        "operation_id": oid,
        "stage_hash": stage_hash,
        "session_id": sid,
        "task_id": tid,
        "borrow_id": bid,
        "publication": "unknown",
        "retryable": False,
        "disposition": "failed_before_any_effect",
        "report_input_sha256": digest(report),
        "publication_calls": 0,
    }


def _prove(c: PgConnection, oid: str, task: dict, sid: str, stage: dict) -> dict:
    """Return the proof of the first recognised failure shape. Each check only reads."""
    first = _invalid_report_proof if stage["error"] == "ValueError" else _proof
    for check in (first, _unstarted_report_proof):
        try:
            return check(c, oid, task, sid, stage["payload_hash"])
        except ValueError:
            continue
    raise ValueError("publication_hold_evidence_incomplete")


def hold_local_quota(service: AutonomyService, sid: str, key: str) -> str | None:
    """Fence a confirmed local admission refusal before the first publication call."""
    oid = "autonomy-publish:" + digest([service.namespace, sid, key])
    with service.lock, service.journal.transaction():
        # A previous hold in this batch may already have deactivated the
        # session. Reconciliation reads only its durable journal, even then.
        task = service.session_task(sid, key, active=False)
        if task["state"] != "experience_staged" or not task.get("report") or task.get("publication"):
            return None
        stage = service.db.execute("SELECT * FROM stages WHERE id=? FOR UPDATE", (oid,)).fetchone()
        if not stage or stage["state"] != "unknown" or stage["payload_hash"] != digest(cleaned(task["report"])):
            return None
        with db.atomic() as c:
            row = c.execute("SELECT error FROM operations WHERE id=? AND state='failed' FOR UPDATE", (oid,)).fetchone()
            if not row:
                return None
            failure = json.loads(row["error"])
            reason = failure.get("error_type")
            if reason not in ("token_limit", "call_limit") or failure.get("detail") != "LLMAdmissionError":
                return None
            if c.execute("SELECT 1 FROM llm_attempts WHERE operation_id=? OR execution_id=?", (oid, oid)).fetchone():
                return None
            try:
                proof = _proof(c, oid, task, sid, stage["payload_hash"])
            except ValueError:
                return None
            if proof["attempt_ids"] or proof["unadmitted_candidates"]:
                return None
            proof.update(publication="not_dispatched", reason=reason, publication_calls=0)
            existing = c.execute("SELECT proof FROM publication_holds WHERE operation_id=?", (oid,)).fetchone()
            if existing:
                if json.loads(existing[0]) != proof:
                    return None
            else:
                c.execute("INSERT INTO publication_holds(operation_id,proof) VALUES (?,?)", (oid, json.dumps(proof, sort_keys=True)))
                c.execute("UPDATE tasks SET status='закрыта',learning_allowed=0 WHERE id=? AND agent_id=?", (task["task_id"], task["agent_id"]))
        service.record_publication_hold("hold:" + oid, sid, key, proof)
        service.db.execute("UPDATE stages SET state='not_dispatched',error=? WHERE id=?", (reason, oid))
        service._save_task(sid, key, {**task, "closed_without_learning": reason}, "experience_staged")
        return str(reason)


def isolate(service: AutonomyService, sid: str, key: str, *, owner_key_file: str | Path | None = None) -> dict:
    """Use owner authorization to isolate an unresolved publication and retain its recovery receipt."""
    oid = "autonomy-publish:" + digest([service.namespace, sid, key])
    event_id = "hold:" + oid
    service.verify_journal()
    task = service.session_task(sid, key, active=False)
    stage = service.db.execute("SELECT * FROM stages WHERE id=?", (oid,)).fetchone()
    _require(task["state"] == "experience_staged" and task.get("report") and not task.get("publication"))
    if not stage or stage["state"] != "unknown" or stage["payload_hash"] != digest(cleaned(task["report"])):
        raise ValueError("publication_hold_evidence_incomplete")
    pending = {r[0]: r[1] for r in service.db.execute("SELECT id,payload_hash FROM blocking_stages WHERE id!=?", (oid,))}
    for other_sid, other_key in service.db.execute("SELECT session_id,task_key FROM tasks WHERE state IN ('experience_staged','running','recovery_required')"):
        if (other_sid, other_key) == (sid, key):
            continue
        other = service.session_task(other_sid, other_key, active=False)
        _require(other.get("task_id") and other["task_id"] != task["task_id"] and other.get("borrow_id") != task["borrow_id"])
        other_oid = "autonomy-publish:" + digest([service.namespace, other_sid, other_key])
        if other_oid in pending:
            _require(other.get("report") and pending.pop(other_oid) == digest(cleaned(other["report"])))
    _require(not pending)
    # First fence the core replay entrypoint. A crash between the two databases
    # leaves the journal blocking until the owner repeats this exact disposition.
    with db.atomic() as c:
        existing = c.execute(
            "SELECT proof FROM publication_holds WHERE operation_id=? UNION ALL SELECT proof FROM predispatch_report_holds WHERE operation_id=?", (oid, oid)
        ).fetchone()
        if existing:
            proof = json.loads(existing["proof"])
            _require((proof["operation_id"], proof["stage_hash"], proof["session_id"], proof["task_id"]) == (oid, stage["payload_hash"], sid, task["task_id"]))
            predispatch = "disposition" in proof
        else:
            proof = _prove(c, oid, task, sid, dict(stage))
            predispatch = "disposition" in proof
        # A report that was set aside before it was published needs the owner's own key.
        if (predispatch or proof.get("unadmitted_candidates")) and not owner_key_matches(service.root / "host.key", owner_key_file):
            raise PermissionError("owner_credential_invalid")
        if not existing:
            if predispatch:
                c.execute(
                    "INSERT INTO predispatch_report_holds(operation_id,logical_key,proof) VALUES (?,?,?)",
                    (oid, "report:" + task["task_id"], json.dumps(proof, sort_keys=True)),
                )
                c.execute("UPDATE borrows SET closed_at=? WHERE id=? AND closed_at IS NULL", (db.now(), task["borrow_id"]))
            else:
                c.execute("INSERT INTO publication_holds(operation_id,proof) VALUES (?,?)", (oid, json.dumps(proof, sort_keys=True)))
            c.execute("UPDATE tasks SET status='закрыта',learning_allowed=0 WHERE id=? AND agent_id=?", (task["task_id"], task["agent_id"]))
    receipt = service.record_publication_hold(event_id, sid, key, proof)
    if not service.db.execute("SELECT 1 FROM tasks WHERE session_id=? AND state IN ('running','recovery_required')", (sid,)).fetchone():
        service.off(sid)
    return {
        "status": "held",
        "publication": "unknown",
        "operation_id": oid,
        "retryable": False,
        "session_status": service.status(sid)["status"],
        "receipt": receipt,
    }
