"""Private Codex capture with explicit owner-enabled, task-bound forwarding.

Forwarding applies signed host observations locally; it never calls models,
opens a task, or upgrades client qualification or model visibility.
"""

from __future__ import annotations

from ..storage import pg
from .query_service import QueryService, load_observation_bindings

import argparse
import hashlib
import hmac
from pathlib import Path, PureWindowsPath
from ..storage import host_journals
import sys
import time
import uuid
from typing import Never

from ..experience.memory_readiness import strict_json
from .terminal_profile import load_config
from ..foundation.runtime_io import canonical, external_path, read_bounded

MAX_EVENT_BYTES = 8 * 1024 * 1024
EVENTS = {"SessionStart", "UserPromptSubmit", "Stop", "Interrupt", "PostToolUse"}


class CaptureError(ValueError):
    """An error code safe to print to a hook host."""


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _identifier(value: object, name: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or any(ord(character) < 32 for character in value):
        raise CaptureError("invalid_" + name)
    return value


def _owner(config: dict[str, object]) -> dict[str, str]:
    owner = config.get("host_binding")
    fields = ("session_id", "project_id", "project_path", "client", "build")
    if not isinstance(owner, dict) or not all(isinstance(owner.get(field), str) for field in fields):
        raise CaptureError("owner_scope_mismatch")
    return {field: owner[field] for field in fields}


def _root(config: dict[str, object], name: str) -> Path:
    path = config.get(name)
    if not isinstance(path, (str, Path)):
        raise CaptureError("invalid_" + name)
    return external_path(path)


def _parse(raw: bytes) -> tuple[dict[str, object], dict[str, object]]:
    if not isinstance(raw, bytes) or len(raw) > MAX_EVENT_BYTES:
        raise CaptureError("event_size_invalid")
    try:
        value = strict_json(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise CaptureError("event_json_invalid") from None
    if not isinstance(value, dict) or not isinstance(value.get("hook_event_name"), str) or value["hook_event_name"] not in EVENTS:
        raise CaptureError("unsupported_hook_event")
    event = value["hook_event_name"]
    session = _identifier(value.get("session_id"), "session_id")
    agent = _identifier(value.get("agent_id"), "agent_id", optional=True)
    turn = _identifier(value.get("turn_id"), "turn_id", optional=event == "SessionStart")
    cwd = _identifier(value.get("cwd"), "cwd")
    if cwd is None or (not Path(cwd).is_absolute() and not PureWindowsPath(cwd).is_absolute()):
        raise CaptureError("absolute_cwd_required")
    tool = _identifier(value.get("tool_use_id"), "tool_use_id", optional=True) if event == "PostToolUse" else None
    if event == "PostToolUse":
        _identifier(value.get("tool_name"), "tool_name")
        if "tool_input" not in value or "tool_response" not in value:
            raise CaptureError("tool_fields_missing")
    if event == "UserPromptSubmit" and not isinstance(value.get("prompt"), str):
        raise CaptureError("prompt_missing")
    if event == "SessionStart" and value.get("source") not in ("startup", "resume", "clear", "compact", "fork"):
        raise CaptureError("session_source_invalid")
    return value, {"session_id": session, "agent_id": agent, "turn_id": turn, "cwd": cwd, "hook_event_name": event, "tool_use_id": tool}


def _bounded_json(path: Path, name: str) -> tuple[object, bytes]:
    with path.open("rb") as stream:
        try:
            raw = read_bounded(stream, MAX_EVENT_BYTES, name + "_size_invalid")
        except ValueError as exc:
            raise CaptureError(str(exc)) from None
    try:
        return strict_json(raw.decode("utf-8-sig")), raw
    except (ValueError, UnicodeError):
        raise CaptureError(name + "_json_invalid") from None


def _task_binding(config: dict[str, object], binding_path: str | Path | None, identity: dict[str, object]) -> dict[str, object] | None:
    if binding_path is None:
        return None
    path = external_path(binding_path)
    if not path.is_relative_to(_root(config, "data_root")):
        raise CaptureError("binding_outside_runtime")
    binding, _ = _bounded_json(path, "binding")
    if (
        not isinstance(binding, dict)
        or binding.get("schema") != "era-codex-hook-bindings-v1"
        or binding.get("namespace") != config["namespace"]
        or not isinstance(binding.get("bindings"), list)
    ):
        raise CaptureError("binding_schema_invalid")
    matches = []
    seen = set()
    for entry in binding["bindings"]:
        if not isinstance(entry, dict) or set(entry) != {"session_id", "agent_id", "turn_id", "task_key"}:
            raise CaptureError("binding_fields_invalid")
        sid = _identifier(entry["session_id"], "binding_session")
        aid = _identifier(entry["agent_id"], "binding_agent", optional=True)
        tid = _identifier(entry["turn_id"], "binding_turn")
        _identifier(entry["task_key"], "binding_task")
        key = (sid, aid, tid)
        if key in seen:
            raise CaptureError("binding_duplicate_identity")
        seen.add(key)
        if key == tuple(identity[name] for name in ("session_id", "agent_id", "turn_id")):
            matches.append(entry)
    if not matches:
        return None
    return {
        "task_key": matches[0]["task_key"],
        "owner_binding_sha256": _sha(canonical(matches[0]).encode()),
        "agent_identity_known": identity["agent_id"] is not None,
    }


def _project_scope(config: dict[str, object], identity: dict[str, object], mapping_path: str | Path | None) -> dict[str, object]:
    owner = _owner(config)
    if owner["session_id"] != identity["session_id"]:
        raise CaptureError("owner_scope_mismatch")
    project = Path(owner["project_path"])
    if not project.is_absolute():
        raise CaptureError("absolute_owner_project_required")
    cwd = identity.get("cwd")
    if not isinstance(cwd, str):
        raise CaptureError("invalid_cwd")
    mapping_sha = None
    if mapping_path is not None:
        path = external_path(mapping_path)
        if not path.is_relative_to(_root(config, "data_root")):
            raise CaptureError("mapping_outside_runtime")
        mapping, raw = _bounded_json(path, "mapping")
        if (
            not isinstance(mapping, dict)
            or set(mapping) != {"schema", "namespace", "source_project_path", "target_project_path"}
            or mapping["schema"] != "era-codex-hook-path-mapping-v1"
            or mapping["namespace"] != config["namespace"]
            or not isinstance(mapping["source_project_path"], str)
            or not isinstance(mapping["target_project_path"], str)
            or not PureWindowsPath(mapping["source_project_path"]).is_absolute()
            or PureWindowsPath(mapping["source_project_path"]) != PureWindowsPath(cwd)
            or not Path(mapping["target_project_path"]).is_absolute()
            or Path(mapping["target_project_path"]).resolve() != project.resolve()
        ):
            raise CaptureError("owner_path_mapping_mismatch")
        mapping_sha = _sha(raw)
    elif not Path(cwd).is_absolute() or Path(cwd).resolve() != project.resolve():
        raise CaptureError("owner_scope_mismatch")
    return {"project_path": str(project.resolve()), "path_mapping_sha256": mapping_sha}


def _queue(config: dict[str, object]) -> pg.PgConnection:
    # The queue now lives in its own Postgres schema, keyed by this logical
    # path, rather than a private on-disk SQLite file; there is no OS-level
    # permission bit to check anymore (access control is the DB credential).
    root = _root(config, "runtime_root") / "codex-hooks"
    path = external_path(root / "captures")
    return host_journals.open_hook_queue(path)


def capture(
    config_path: str | Path, raw: bytes, *, binding_path: str | Path | None = None, path_mapping: str | Path | None = None, now: float | None = None
) -> dict:
    """Append an original event and signed metadata; no state is applied."""
    config = load_config(config_path)
    payload, identity = _parse(raw)
    scope = _project_scope(config, identity, path_mapping)
    owner = _owner(config)
    binding = _task_binding(config, binding_path, identity)
    key = Path(config["host_key_path"]).read_bytes()
    if len(key) != 32:
        raise CaptureError("host_key_invalid")
    payload_hash = _sha(canonical(payload).encode("utf-8"))
    # Only a documented tool invocation ID is treated as a stable event identity.
    # No fabricated nonce or content hash can turn lifecycle hooks into exact-once.
    precise = identity["hook_event_name"] == "PostToolUse" and identity["tool_use_id"] is not None
    identity_fields = {name: identity[name] for name in ("session_id", "agent_id", "turn_id", "hook_event_name")}
    identity_fields["namespace"] = config["namespace"]
    identity_fields["tool_use_id" if precise else "content_sha256"] = identity["tool_use_id"] if precise else payload_hash
    event_id = "codex-hook:" + _sha(canonical(identity_fields).encode("utf-8"))
    state = "pending_bound" if binding else "pending_unbound"
    captured_at = time.time() if now is None else float(now)
    if not 0 < captured_at < float("inf"):
        raise CaptureError("capture_time_invalid")
    db = _queue(config)
    try:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT q.payload_sha256,q.state,c.signed_body FROM event_queue q JOIN captures c ON c.capture_id=q.first_capture_id WHERE q.event_id=?",
            (event_id,),
        ).fetchone()
        prior_body = _verified(key, strict_json(previous[2])) if previous is not None else None
        binding_changed = prior_body is not None and (
            prior_body["owner_binding"] != binding
            or any(prior_body[name] != owner[name] for name in ("client", "build", "project_id"))
            or prior_body["project_scope"] != scope
        )
        outcome = "new" if previous is None else ("duplicate" if previous[0] == payload_hash and not binding_changed else "conflict")
        # Capture replay cannot silently retarget a known tool invocation, nor
        # turn an unbound hook into bound evidence. Keep its first canonical
        # capture and every later raw record; an explicit owner review must
        # resolve conflicting payloads or bindings before any future consumer.
        queue_state = "conflict_requires_review" if outcome == "conflict" else previous[1] if previous is not None else state
        if outcome == "duplicate" and prior_body is not None:
            db.commit()
            return {
                "status": "LIMITED",
                "capture": outcome,
                "event_id": event_id,
                "state": queue_state,
                "identity_precision": prior_body["identity_precision"],
                "agent_identity_known": prior_body["agent_identity_known"],
                "application": "not_applied",
                "model_visibility": "not_established",
                "paid_calls": 0,
            }
        # The delivery worker only requires a tool name, a hash of its input,
        # and its observation source. Prompt, command input and extra hook fields
        # never enter the local queue. An unbound capture retains metadata only.
        from .autonomy import digest

        fields = {}
        if binding and outcome == "new" and identity["hook_event_name"] == "PostToolUse":
            fields = {"tool_name": payload["tool_name"], "input_sha256": digest(payload["tool_input"]), "tool_response": payload["tool_response"]}
        stored = canonical(fields).encode()
        # Bound unresolved observations retain the bytes needed for reconciliation.
        # Once forwarding is terminal, keep dedup receipts for seven days.
        expired = db.execute(
            "SELECT q.event_id FROM event_queue q JOIN captures c ON c.capture_id=q.first_capture_id "
            "WHERE c.captured_at<? AND q.state IN ('pending_unbound','forwarded','metadata_only')",
            (captured_at - 7 * 86400,),
        ).fetchall()
        for (old_id,) in expired:
            for table in ("captures", "forwarding", "event_queue"):
                db.execute(f"DELETE FROM {table} WHERE event_id=?", (old_id,))
        usage = db.execute("SELECT coalesce(sum(length(raw_event)),0),count(*) FROM captures").fetchone()
        if usage is None:
            raise CaptureError("capture_usage_unavailable")
        used, count = usage
        if used + len(stored) > 32 * 1024 * 1024 or count >= 10000:
            db.commit()  # Keep the expiry cleanup, otherwise a full queue could never drain.
            raise CaptureError("pending_observations_byte_limit")
        capture_id = "capture:" + uuid.uuid4().hex
        body = {
            "schema": "era-codex-hook-capture-v1",
            "namespace": config["namespace"],
            "capture_id": capture_id,
            "event_id": event_id,
            "captured_at": captured_at,
            "client": owner["client"],
            "build": owner["build"],
            "project_id": owner["project_id"],
            "project_scope": scope,
            "identity": identity,
            "owner_binding": binding,
            "queue_state": queue_state,
            "payload_sha256": payload_hash,
            "original_event_sha256": _sha(raw),
            "stored_fields_sha256": _sha(stored),
            "identity_precision": "tool_use_id" if precise else "content_dedup_only",
            "agent_identity_known": identity["agent_id"] is not None,
            "capture_outcome": outcome,
            "application": "not_applied",
            "model_visibility": "not_established",
            "task_finished": False,
            "task_success": None,
        }
        db.execute("INSERT INTO captures VALUES(?,?,?,?,?,?)", (capture_id, event_id, outcome, canonical(_signed(key, body)), stored, captured_at))
        if previous is None:
            db.execute("INSERT INTO event_queue VALUES(?,?,?,?)", (event_id, payload_hash, capture_id, state))
        elif outcome == "conflict":
            db.execute("UPDATE event_queue SET state='conflict_requires_review' WHERE event_id=?", (event_id,))
        db.commit()
    finally:
        db.close()
    return {
        "status": "LIMITED",
        "capture": outcome,
        "event_id": event_id,
        "state": queue_state,
        "identity_precision": body["identity_precision"],
        "agent_identity_known": body["agent_identity_known"],
        "application": "not_applied",
        "model_visibility": "not_established",
        "paid_calls": 0,
    }


def _signature(key: bytes, body: dict[str, object]) -> str:
    return hmac.new(key, canonical(body).encode(), hashlib.sha256).hexdigest()


def _signed(key: bytes, body: dict[str, object]) -> dict[str, object]:
    return {"body": body, "signature": _signature(key, body)}


def _verified(key: bytes, signed: object) -> dict[str, object]:
    if not isinstance(signed, dict):
        raise CaptureError("capture_signature_invalid")
    body, signature = signed.get("body"), signed.get("signature")
    if not isinstance(body, dict) or not isinstance(signature, str) or not signature.isascii() or not hmac.compare_digest(_signature(key, body), signature):
        raise CaptureError("capture_signature_invalid")
    return body


def _approved_observations(service: QueryService) -> tuple[dict[str, object], str]:
    try:
        values, raw = load_observation_bindings(service.root)
    except ValueError as exc:
        raise CaptureError(str(exc)) from None
    return values, _sha(raw)


def _service_owner(service: QueryService, config: dict[str, object]) -> None:
    owner = _owner(config)
    with service.lock:
        session = service.session_binding(owner["session_id"], active=False)
    if (
        session.get("namespace") != config["namespace"]
        or any(session.get(name) != owner[name] for name in ("session_id", "project_id", "client", "build"))
        or Path(session["project_path"]).resolve() != Path(owner["project_path"]).resolve()
    ):
        raise CaptureError("service_owner_mismatch")


def _captured_owner(
    config: dict[str, object], db: pg.PgConnection, event_id: str, key: bytes, binding_path: str | Path | None, path_mapping: str | Path | None
) -> tuple[dict[str, object], dict[str, object]]:
    row = db.execute(
        "SELECT q.state,c.signed_body,c.raw_event FROM event_queue q JOIN captures c ON c.capture_id=q.first_capture_id WHERE q.event_id=?", (event_id,)
    ).fetchone()
    if row is None or row[0] == "conflict_requires_review":
        raise CaptureError("capture_conflict_requires_review")
    body = _verified(key, strict_json(row[1]))
    identity = body.get("identity")
    payload = strict_json(row[2].decode()) if row[2] else {}
    if not isinstance(identity, dict) or not isinstance(payload, dict):
        raise CaptureError("captured_owner_mismatch")
    if row[2] and _sha(row[2]) != body["stored_fields_sha256"]:
        raise CaptureError("captured_owner_mismatch")
    if (
        not row[2]
        and body["owner_binding"]
        and identity["hook_event_name"] == "PostToolUse"
        and not db.execute("SELECT 1 FROM forwarding WHERE event_id=? LIMIT 1", (event_id,)).fetchone()
    ):
        raise CaptureError("pending_observation_expired")
    scope = _project_scope(config, identity, path_mapping)
    owner = _owner(config)
    if (
        body.get("namespace") != config["namespace"]
        or body.get("event_id") != event_id
        or body.get("identity") != identity
        or any(body.get(name) != owner[name] for name in ("client", "build", "project_id"))
        or body.get("project_scope") != scope
        or owner["client"] != "codex"
    ):
        raise CaptureError("captured_owner_mismatch")
    binding = _task_binding(config, binding_path, identity)
    if body.get("owner_binding") != binding:
        raise CaptureError("capture_binding_changed")
    return body, payload


def _translation(
    service: QueryService, config: dict[str, object], captured: dict[str, object], payload: dict[str, object], approvals: dict[str, object]
) -> list[dict[str, object]]:
    """One immutable translation; task identity is never derived from current task."""
    owner = _owner(config)
    identity, binding = captured.get("identity"), captured.get("owner_binding")
    if not isinstance(identity, dict) or not isinstance(binding, dict):
        raise CaptureError("captured_owner_mismatch")
    sid, task = owner["session_id"], binding["task_key"]
    with service._query_transaction():
        current = service._expire_context(service._query_task(sid, task, active=False))
        context = service._context(current)
    kind = identity["hook_event_name"]
    instant = captured["captured_at"]
    base = {"turn_id": identity["turn_id"], "captured_at": instant}
    if kind in {"Stop", "Interrupt"}:
        return [{**base, "event": "turn_checkpoint" if kind == "Stop" else "interrupted"}]
    if kind != "PostToolUse":
        return []  # SessionStart/prompt capture is not a verified task boundary.
    if payload["tool_name"] in {"era_session", "mcp__era__era_session"}:
        return []  # Returning Era's own answer is not an external environment change.
    observations = [
        {
            **base,
            "event": "query_context_invalidate_v2",
            "scope": "dynamic",
            "expected_context_revision": context["context_revision"],
            "reason": "codex_external_tool_result",
        }
    ]
    source_value = payload["tool_response"]
    if source_value is not None and not isinstance(source_value, (dict, list, str, int, float)):
        return observations
    if isinstance(source_value, str):
        try:
            source_value = strict_json(source_value)
        except ValueError:
            pass
    from ..experience.observation import project

    input_hash = payload["input_sha256"]
    for binding_id, approved in sorted(approvals.items()):
        if (
            not isinstance(approved, dict)
            or approved.get("kind") != "observation"
            or approved.get("tool_name") != payload["tool_name"]
            or approved.get("input_sha256") != input_hash
        ):
            continue
        try:
            project(approved["binding"], source_value)
        except (KeyError, TypeError, ValueError):
            continue  # No inference from missing/malformed selectors.
        observations.append(
            {
                **base,
                "event": "observation_source_v2",
                "binding_id": binding_id,
                "tool_name": payload["tool_name"],
                "input_sha256": input_hash,
                "expected_context_revision": context["context_revision"] + len(observations),
                "environment_revision": context["environment_revision"],
                "observed_at": instant,
                "source_value": source_value,
            }
        )
    return observations


def _forward_bound(config_path: str | Path, event_id: str, *, binding_path: str | Path | None, path_mapping: str | Path | None = None) -> dict[str, object]:
    """Owner-only local forwarding. Every signed body is durable before delivery."""
    config = load_config(config_path)
    key = Path(config["host_key_path"]).read_bytes()
    if len(key) != 32:
        raise CaptureError("host_key_invalid")
    db = _queue(config)
    service = None
    try:
        db.execute("BEGIN IMMEDIATE")
        captured, payload = _captured_owner(config, db, event_id, key, binding_path, path_mapping)
        identity, binding = captured.get("identity"), captured.get("owner_binding")
        if not isinstance(identity, dict) or not isinstance(binding, dict) or identity["hook_event_name"] not in {"PostToolUse", "Stop", "Interrupt"}:
            db.commit()
            return {"status": "LIMITED", "host_events": "not_bound_or_unsupported", "paid_calls": 0}
        from .terminal_service import create_service

        def no_models(*args: object, **kwargs: object) -> Never:
            raise CaptureError("hook_model_dispatch_forbidden")

        service = create_service(config, completion_factory=no_models)
        _service_owner(service, config)
        approvals, approval_sha = _approved_observations(service)
        rows = db.execute(
            "SELECT ordinal,signed_event,approvals_sha256,state,receipt FROM forwarding WHERE event_id=? ORDER BY ordinal", (event_id,)
        ).fetchall()
        if not rows:
            observations = _translation(service, config, captured, payload, approvals)
            if not observations:
                db.execute("UPDATE event_queue SET state='metadata_only' WHERE event_id=?", (event_id,))
                db.commit()
                return {"status": "LIMITED", "host_events": "capture_only", "paid_calls": 0}
            for ordinal, observation in enumerate(observations):
                translated = {
                    "namespace": config["namespace"],
                    "session_id": identity["session_id"],
                    "task_key": binding["task_key"],
                    "event_id": "codex-forward:" + _sha(event_id.encode()) + ":" + str(ordinal),
                    "observation": observation,
                    "codex_capture_sha256": _sha(canonical(captured).encode()),
                    "codex_host": {name: captured[name] for name in ("client", "build", "project_id", "project_scope", "owner_binding")},
                    "codex_approvals_sha256": approval_sha,
                }
                db.execute("INSERT INTO forwarding VALUES(?,?,?,?,?,NULL)", (event_id, ordinal, canonical(_signed(key, translated)), approval_sha, "pending"))
        db.commit()  # Delivery cannot occur before immutable signed bytes exist.
        while True:
            db.execute("BEGIN IMMEDIATE")
            _captured_owner(config, db, event_id, key, binding_path, path_mapping)
            row = db.execute(
                "SELECT ordinal,signed_event,approvals_sha256,state,receipt FROM forwarding WHERE event_id=? AND state!='delivered' ORDER BY ordinal LIMIT 1",
                (event_id,),
            ).fetchone()
            if row is None:
                db.execute("UPDATE event_queue SET state='forwarded' WHERE event_id=?", (event_id,))
                db.execute("UPDATE captures SET raw_event=? WHERE capture_id=?", (b"", captured["capture_id"]))
                db.commit()
                return {"status": "LIMITED", "host_events": "delivered", "model_visibility": "not_established", "paid_calls": 0}
            if row[3] == "rejected":
                db.commit()
                return {"status": "LIMITED", "host_events": "rejected", "paid_calls": 0}
            if _approved_observations(service)[1] != row[2]:
                raise CaptureError("observation_approval_changed")
            signed = strict_json(row[1])
            if not isinstance(signed, dict):
                raise CaptureError("capture_signature_invalid")
            translated = _verified(key, signed)
            if (
                translated["namespace"] != config["namespace"]
                or translated["session_id"] != identity["session_id"]
                or translated["task_key"] != binding["task_key"]
                or translated.get("codex_capture_sha256") != _sha(canonical(captured).encode())
                or translated.get("codex_approvals_sha256") != row[2]
            ):
                raise CaptureError("forwarded_event_binding_mismatch")
            try:
                receipt = service.accept_host_event(signed)
            except ValueError as exc:
                # Exact semantic rejection cannot be repaired by restamping the
                # event or extending its captured time/TTL. Keep it for review.
                if str(exc) not in {"host_context_revision_mismatch", "observation_time_outside_capture_window", "observation_already_expired"}:
                    raise
                receipt = {"event_id": translated["event_id"], "accepted": False, "terminal": True, "reason": str(exc)}
            if not isinstance(receipt, dict) or receipt.get("event_id") != translated["event_id"]:
                raise CaptureError("host_receipt_mismatch")
            state = "rejected" if receipt.get("accepted") is False and receipt.get("terminal") is True else "delivered"
            if state == "delivered" and (not isinstance(receipt.get("sha256"), str) or len(receipt["sha256"]) != 64):
                raise CaptureError("host_receipt_missing")
            db.execute("UPDATE forwarding SET state=?,receipt=? WHERE event_id=? AND ordinal=?", (state, canonical(receipt), event_id, row[0]))
            db.commit()
    finally:
        db.close()
        if service is not None:
            service.close()


def main(argv: list[str] | None = None) -> int:
    """Read the hook event from standard input and report whether it was forwarded."""
    parser = argparse.ArgumentParser(description="Capture Codex events; explicitly forward owner-bound host observations")
    parser.add_argument("--config", required=True)
    parser.add_argument("--binding")
    parser.add_argument("--forward-bound", action="store_true")
    parser.add_argument("--path-mapping")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
        result = capture(args.config, raw, binding_path=args.binding, path_mapping=args.path_mapping)
        if result["capture"] == "conflict":
            print(canonical({"systemMessage": "Era: conflicting hook event retained privately; no task state applied."}))
            return 1
        if args.forward_bound:
            forwarded = _forward_bound(args.config, result["event_id"], binding_path=args.binding, path_mapping=args.path_mapping)
            print(
                canonical(
                    {"systemMessage": "Era: hook captured; bound host events " + str(forwarded["host_events"]) + "; client qualification remains LIMITED."}
                )
            )
            return 1 if forwarded["host_events"] == "rejected" else 0
        print(canonical({"systemMessage": "Era: hook captured locally; lifecycle integration remains LIMITED."}))
        return 0
    except Exception as exc:
        code = str(exc) if isinstance(exc, CaptureError) else type(exc).__name__
        print(canonical({"systemMessage": "Era: hook capture unavailable (" + code + "); no task state applied."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
