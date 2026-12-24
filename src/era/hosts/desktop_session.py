"""Access standalone Era from the shell of an already open Codex chat.

This local skill client uses the current OS user's permissions. The Codex
thread ID provides correlation, not signed host evidence. Verified learning
from captured tool results is available in the managed terminal host.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

from era.foundation.runtime_io import digest
from era.hosts import direct_local
from era.experience.practice import InvalidApplicationReport
from era.hosts.session_contracts import MAX_TASK_SECONDS
from era.hosts.standalone_session import StandaloneSession


from collections.abc import Collection


_INCOMPLETE = "observation_refresh_incomplete"


def _thread_id() -> str:
    identity = os.environ.get("CODEX_THREAD_ID", "")
    try:
        if str(uuid.UUID(identity)) == identity:
            return identity
    except ValueError:
        pass
    raise ValueError("run_inside_a_codex_chat_with_a_thread_id")


def _json_file(path: str | Path, limit: int, error: str) -> object:
    with Path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(error)

    def unique(items: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_desktop_field:" + key[:80])
            result[key] = value
        return result

    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique)


def _report(path: str | Path) -> dict:
    report = _json_file(path, 4_000_000, "desktop_report_file_too_large")
    required = {"outcome", "journal", "result"}
    optional = {"clarification_id", "experience_candidates", "application_reports", "positive_experience"}
    if not isinstance(report, dict) or not required <= report.keys() <= required | optional:
        raise ValueError("invalid_desktop_report_fields")
    if any(not isinstance(report[key], str) or not report[key].strip() for key in required):
        raise ValueError("invalid_desktop_report_text")
    if not isinstance(report.get("experience_candidates", []), list):
        raise ValueError("invalid_desktop_experience_candidates")
    if not isinstance(report.get("application_reports", []), list):
        raise ValueError("invalid_desktop_application_reports")
    return report


class DesktopBusy(RuntimeError):
    def __init__(self, code: str, detail: dict) -> None:
        super().__init__(code)
        self.detail = detail


def _delivery(owner: StandaloneSession, sid: str, key: str, selected: dict) -> dict:
    visible = {k: v for k, v in selected.items() if k != "selection_trace"}
    if visible.get("state") in {"clarification_required", "declined", "cancelled"}:
        return {"status": visible["state"], "slice": visible}
    if visible.get("application_templates"):
        entries = owner.service._practice_journal(sid, key)
        sources = [
            {"ref": f"journal:{index}", "characters": len(entry["output"])}
            for index, entry in enumerate(entries, 1)
            if entry.get("event") == "tool_result" and isinstance(entry.get("output"), str) and entry["output"].strip()
        ]
        visible["application_evidence"] = {
            "captured": sources,
            "next_action": "cite_exact_captured_output_if_used" if sources else "omit_application_reports_or_supply_signed_host_observation",
        }
        if not sources:
            visible["application_templates"] = []
    if owner.direct is not None and direct_local.local(owner):
        receipt = direct_local.delivery(owner, sid, key, visible, level="prepared")
    else:
        receipt = owner.service.record_delivery(sid, key, "desktop-prepared:" + digest([sid, key, visible]), visible, level="prepared")
    return {"slice": visible, "receipt": receipt}


def _busy_detail(owner: StandaloneSession, binding: dict, current: dict, pending: Collection[str], *, own_binding: bool) -> dict:
    deadline = None
    if len(pending) == 1:
        key = next(iter(pending))
        row = owner.service.db.execute(
            "SELECT deadline FROM standalone_task_limits WHERE session_id=? AND task_key=?",
            (binding["session_id"], key),
        ).fetchone()
        deadline = row[0] if row else None
        # A committed observation can outlive its refresh. Only the original
        # chat may inspect that task, and a different event cannot complete it.
        if (
            own_binding
            and current["status"] != "OFF"
            and not current.get("unresolved_operations")
            and deadline is not None
            and deadline > time.time()
            and not direct_local.local(owner)
            and owner.service.session_task(binding["session_id"], key).get("pending_observation")
        ):
            return {
                "busy": True,
                "reason": _INCOMPLETE,
                "deadline_unix": deadline,
                "next_action": "repeat_signed_follow_up_in_original_chat_with_same_task_key_query_and_observation_file",
                "command": "follow-up",
                "reuse_arguments": ["--task-key", "--query", "--observation-file"],
                "automatic_retry": False,
            }
    if current.get("unresolved_operations"):
        reason, action = "recovery_required", "inspect_owner_journal_and_interrupt_task_in_original_chat"
    elif deadline is not None and deadline <= time.time():
        reason, action = "task_deadline_elapsed", "owner_may_check_expired_task"
    elif any(task["state"] == "recovery_required" for task in current.get("tasks", [])):
        reason = "recovery_required"
        action = "inspect_owner_journal_and_interrupt_task_in_original_chat" if own_binding else "check_status_in_original_chat"
    else:
        reason, action = "active_session", "finish_or_interrupt_in_original_chat"
    return {"busy": True, "reason": reason, "deadline_unix": deadline, "next_action": action}


def dispatch(owner: StandaloneSession, args: argparse.Namespace, sid: str, project: Path) -> dict:
    """Handle a desktop session command against its owner and resolved project."""
    project_path = str(project.resolve())
    project_id = "project-" + digest(project_path)[:24]
    identity = {"session_id": sid, "project_id": project_id, "namespace": owner.config["namespace"]}
    binding = owner.binding or {}
    own_binding = binding.get("session_id") == sid
    if own_binding and (binding["project_id"] != project_id or binding["client"] != "codex-desktop-skill"):
        raise ValueError("desktop_use_original_project_directory_and_client")
    current = owner.status() if binding else {}
    task_rows = current.get("tasks", [])
    if not isinstance(task_rows, list):
        raise ValueError("invalid_session_tasks")
    tasks = {task["task_key"]: task["state"] for task in task_rows}
    pending = {key for key, state in tasks.items() if state in {"running", "recovery_required"}}
    occupied = bool(pending or current.get("unresolved_operations") or (binding and not own_binding and current["status"] != "OFF"))
    detail = _busy_detail(owner, binding, current, pending, own_binding=own_binding) if occupied else {"busy": False}

    if args.action == "status":
        return {
            **identity,
            "status": current["status"] if own_binding else ("busy" if occupied else "available"),
            **detail,
            "publication_mode": "report_only",
            "tasks": current["tasks"] if own_binding else [],
        }

    if args.action == "ask":
        from .standalone_setup import _label

        _label(args.task_key, "task_key")
        # start() would normally interrupt a different session. This client
        # must never displace a live chat or an unresolved owner operation.
        if detail.get("reason") == _INCOMPLETE:
            raise DesktopBusy(_INCOMPLETE, detail)
        if detail.get("reason") == "recovery_required" or tasks.get(args.task_key) == "recovery_required":
            raise DesktopBusy("standalone_recovery_required", detail)
        if pending and (not own_binding or pending != {args.task_key}) or binding and not own_binding and current["status"] != "OFF":
            raise DesktopBusy("finish_or_interrupt_current_task_in_its_codex_chat", detail)
        if not args.text.strip() or not 1 <= args.budget <= 6000:
            raise ValueError("nonempty_task_and_budget_from_1_to_6000_required")
        if owner.direct is not None and direct_local.local(owner):
            prior = owner.service.db.execute(
                "SELECT state FROM fa_tasks WHERE lane=? AND sid=? AND task_key=?", (owner.direct.lane, sid, args.task_key)
            ).fetchone()
        else:
            prior = owner.service.db.execute("SELECT state FROM tasks WHERE session_id=? AND task_key=?", (sid, args.task_key)).fetchone()
        if prior and prior[0] != "running":
            raise ValueError("use_new_task_key_for_finished_task")
        owner.start(sid, project_id, project_path, client="codex-desktop-skill", build="desktop-skill-v1", capabilities=["era-standalone-v1"])
        row = owner.service.db.execute(
            "SELECT deadline FROM standalone_task_limits WHERE session_id=? AND task_key=?",
            (sid, args.task_key),
        ).fetchone()
        deadline = row[0] if row else time.time() + MAX_TASK_SECONDS
        try:
            if owner.direct is not None and direct_local.local(owner):
                opened = owner.open_task(args.task_key, args.text, deadline=deadline, collect_experience=False)
            else:
                opened = owner.open_task(args.task_key, args.text, deadline=deadline)
        except Exception:
            # A definitely unsent admission has no active task to finish. Free
            # this desktop binding, retaining the request and its failure record.
            state = owner.status()
            live_tasks = state["tasks"]
            if (
                isinstance(live_tasks, list)
                and not state["unresolved_operations"]
                and not any(t["state"] in {"running", "recovery_required"} for t in live_tasks)
            ):
                owner.service.off(sid)
            raise
        selected = owner.query(args.task_key, budget=args.budget)
        # A fresh installation can still assemble a task-specific worker brief
        # before it has any stored experience to retrieve.
        passport = {} if direct_local.local(owner) else opened["passport"]
        if not isinstance(passport, dict):
            raise ValueError("invalid_task_passport")
        return {
            **identity,
            "status": "slice_prepared",
            "task_key": args.task_key,
            "task_id": opened["task_id"],
            "agent_id": opened["agent_id"],
            "worker_brief": passport.get("system_prompt", ""),
            "experience_request": opened.get("experience_request", {}),
            **_delivery(owner, sid, args.task_key, selected),
            **owner.model_call_summary(args.task_key),
        }

    if args.action == "finish":
        finish_id = "desktop-finish:" + digest([sid, project_id, args.task_key])
        saved = owner.service.db.execute(
            "SELECT body FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='desktop_finish_receipt'", (finish_id, sid, args.task_key)
        ).fetchone()
        if saved:
            entry = json.loads(saved[0])
            if entry["report_sha256"] != digest(_report(args.report_file)):
                raise ValueError("task_result_already_recorded")
            if own_binding and current["status"] != "OFF" and not pending and (direct_local.local(owner) or tasks.get(args.task_key) == "experience_staged"):
                owner.close()
            response = entry["response"]
            if "publication_receipt" not in response and response.get("publication") == "not_requested":
                from era.hosts.report_receipts import report_receipt

                response["publication_receipt"] = report_receipt(response["receipt"], "not_requested", requested=False, outcome=None)
            return response
    if not own_binding:
        raise ValueError("task_must_be_closed_in_its_own_codex_chat")
    if args.task_key not in tasks:
        raise ValueError("unknown_desktop_task_key")
    if args.action == "answer-clarification":
        if tasks[args.task_key] != "running" or current["status"] == "OFF":
            raise ValueError("desktop_task_is_not_running")
        selected = owner.answer_clarification(args.task_key, clarification_id=args.clarification_id, answer=args.answer)
        return {
            **identity,
            "task_key": args.task_key,
            "status": "slice_updated",
            **_delivery(owner, sid, args.task_key, selected),
            **owner.model_call_summary(args.task_key),
        }
    if args.action == "retry-encoding":
        selected = owner.retry_encoding(args.task_key, recovery_id=args.recovery_id)
        if selected.get("state") in {"clarification_required", "declined", "cancelled"}:
            return {**identity, "task_key": args.task_key, **_delivery(owner, sid, args.task_key, selected)}
        recovery = selected["encoding_recovery"]
        if not isinstance(recovery, dict):
            raise RuntimeError("invalid_encoding_recovery_receipt")
        return {
            **identity,
            "task_key": args.task_key,
            "status": recovery["status"],
            **_delivery(owner, sid, args.task_key, selected),
            **owner.model_call_summary(args.task_key),
        }
    if args.action == "clarify":
        if tasks[args.task_key] != "running" or current["status"] == "OFF":
            raise ValueError("desktop_task_is_not_running")
        selected = owner.clarify_address(args.task_key, choice_id=args.choice_id, clarification_id=args.clarification_id)
        return {
            **identity,
            "task_key": args.task_key,
            "status": "slice_updated",
            **_delivery(owner, sid, args.task_key, selected),
            **owner.model_call_summary(args.task_key),
        }
    if args.action == "follow-up":
        if detail.get("reason") == _INCOMPLETE and args.task_key in pending and not args.observation_file:
            raise DesktopBusy(_INCOMPLETE, detail)
        recovering = (
            tasks[args.task_key] == "recovery_required" and args.observation_file and owner.service.session_task(sid, args.task_key).get("pending_observation")
        )
        if (tasks[args.task_key] != "running" and not recovering) or current["status"] == "OFF":
            raise ValueError("desktop_task_is_not_running")
        if not args.query.strip():
            raise ValueError("follow_up_query_required")
        event_id = args.observation_event_id
        signed = None
        if args.observation_file:
            document = _json_file(args.observation_file, 4_000_000, "desktop_observation_file_too_large")
            if not isinstance(document, dict):
                raise ValueError("desktop_observation_scope_mismatch")
            signed = document
            body = signed.get("body")
            if not isinstance(body, dict) or any(
                body.get(k) != v for k, v in (("namespace", identity["namespace"]), ("session_id", sid), ("task_key", args.task_key))
            ):
                raise ValueError("desktop_observation_scope_mismatch")
            observation = body.get("observation")
            if not isinstance(observation, dict) or observation.get("event") not in {"tool_result", "observation_source"}:
                raise ValueError("desktop_observation_kind_invalid")
            event_id = body.get("event_id")
        selected = owner.follow_up(args.task_key, observation_event_id=event_id, query=args.query, signed=signed)
        return {
            **identity,
            "task_key": args.task_key,
            "status": "slice_updated",
            "observation_event_id": event_id,
            **_delivery(owner, sid, args.task_key, selected),
            **owner.model_call_summary(args.task_key),
        }
    if args.action == "interrupt":
        if tasks[args.task_key] not in {"running", "recovery_required", "failed", "expired"}:
            raise ValueError("desktop_task_is_not_running")
        receipt = owner.interrupt_task(args.task_key, "desktop_worker_interrupted")
        owner.close()
        return {**identity, "task_key": args.task_key, "status": "interrupted", "receipt": receipt}
    if current["status"] == "OFF" or tasks[args.task_key] not in {"running", "experience_staged"}:
        raise ValueError("desktop_task_is_not_running")
    from contextlib import nullcontext

    # For FA-only tasks the report closes the task. Save the replay receipt in
    # the same transaction so a transient failure leaves the task retryable.
    with owner.service.journal.transaction() if direct_local.local(owner) else nullcontext():
        response = _finish(owner, args, identity, sid)
    if response["status"] == "report_recorded":
        owner.close()
    return response


def _finish(owner: StandaloneSession, args: argparse.Namespace, identity: dict, sid: str) -> dict:
    finish_id = "desktop-finish:" + digest([sid, identity["project_id"], args.task_key])
    report = _report(args.report_file)
    result = dict(owner.submit_report(args.task_key, publish=False, **report))
    if result.get("state") == "clarification_required":
        return {**identity, "task_key": args.task_key, "status": "clarification_required", **result}
    owner.complete_without_learning(args.task_key, "desktop_report_only")
    calls = owner.model_call_summary(args.task_key)
    response = {
        **identity,
        "task_key": args.task_key,
        "status": "report_recorded",
        "outcome_verification": "unverified_claim",
        "publication": result["publication"],
        "publication_receipt": result["publication_receipt"],
        "receipt": result["task_result"],
        **calls,
    }
    owner.service.record_desktop_finish(finish_id, sid, args.task_key, digest(report), response)
    return response


def main(argv: list[str] | None = None) -> int:
    """Dispatch the desktop command and emit its session result."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Absolute path to owner-session.json")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="Inspect connection without opening a session or calling a model")
    ask = sub.add_parser("ask", help="Admit the task and return the selected experience")
    ask.add_argument("--task-key", required=True)
    ask.add_argument("--text", required=True)
    ask.add_argument("--budget", type=int, default=6000)
    retry = sub.add_parser("retry-encoding", help="Retry a confirmed situation encoding failure within the same task")
    retry.add_argument("--task-key", required=True)
    retry.add_argument("--recovery-id", required=True, help="Reuse this ID to retrieve the same attempt")
    answer = sub.add_parser("answer-clarification", help="Reply to the pending FA read question")
    answer.add_argument("--task-key", required=True)
    answer.add_argument("--clarification-id", required=True)
    answer.add_argument("--answer", required=True, help="Provide new context or unknown to request a final decision")
    clarify = sub.add_parser("clarify", help="Choose the intended scope from the current slice's alternatives")
    clarify.add_argument("--task-key", required=True)
    clarify.add_argument("--clarification-id", required=True)
    clarify.add_argument("--choice-id", required=True)
    follow = sub.add_parser("follow-up", help="Update the same task's experience after a host observation")
    follow.add_argument("--task-key", required=True)
    follow.add_argument("--query", required=True, help="Search text or clarified intent")
    evidence = follow.add_mutually_exclusive_group(required=True)
    evidence.add_argument("--observation-event-id", help="An observation already accepted from the host for this task")
    evidence.add_argument("--observation-file", help="A host-signed UTF-8 JSON observation for this task")
    finish = sub.add_parser("finish", help="Record the worker's report and release the session")
    finish.add_argument("--task-key", required=True)
    finish.add_argument("--report-file", required=True)
    sub.add_parser("interrupt", help="Interrupt this chat's task and release the session").add_argument("--task-key", required=True)
    args = parser.parse_args(argv)
    try:
        sid = _thread_id()
        with StandaloneSession(args.config) as owner:
            try:
                result = dispatch(owner, args, sid, Path.cwd())
            finally:
                owner.release_between_desktop_commands()
    except InvalidApplicationReport as exc:
        print(
            json.dumps(
                {
                    "status": "report_needs_correction",
                    "error": exc.code,
                    "field": exc.field,
                    "detail": exc.detail,
                    "next_action": "correct_the_report_and_resubmit_in_this_chat",
                }
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        # Core exceptions can carry private upstream response text. Return
        # only stable diagnostic codes; never echo model output or credentials.
        code = str(exc).split(":", 1)[0]
        if code in {"FA_task_admission_incomplete", "FA_agent_assembly_incomplete", "FA_publication_not_complete"}:
            code = code.lower()
        elif not re.fullmatch("[a-z][a-z0-9_]{0,100}", code):
            code = type(exc).__name__
        if isinstance(exc, DesktopBusy):
            print(json.dumps({"status": "busy", "error": code, **exc.detail}), file=sys.stderr)
        elif code == "standalone_root_has_live_owner":
            print(
                json.dumps(
                    {
                        "status": "busy",
                        "error": code,
                        "busy": True,
                        "reason": "owner_command_active",
                        "deadline_unix": None,
                        "next_action": "wait_for_owner_command_to_finish",
                    }
                ),
                file=sys.stderr,
            )
        else:
            print(json.dumps({"status": "error", "error": code}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
