"""Model calls for the configured Era roles and their operation-scoped usage."""

from __future__ import annotations
from collections.abc import Iterator
from era.models.model_role_transport import ModelRoleTransport

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import logging
import math
import re
import time
import uuid
from typing import Any, TypedDict, Unpack

from ..foundation import config
from .model_role_transport import ModelRole, active_role
from .transport_common import complete_text, context_token_bound, parse_usage
from ..foundation.callcontext import call_scope as call_scope, current_scope
from ..foundation.llm_errors import (
    LLMError,
    LLMNetworkError,
    LLMConfigError,
    LLMSchemaError,
    LLMJSONError,
    LLMBudgetError,
    LLMTelemetryError,
    strict_bool as strict_bool,
    redact_error as redact_error,
)
from typing import Never


_LAST_ATTEMPT: ContextVar[str | None] = ContextVar("era_local_physical_attempt", default=None)
_ROLE_TRANSPORT: ContextVar[ModelRoleTransport | None] = ContextVar("era_role_transport", default=None)


def require_role_transport(operation_id: str | None = None) -> ModelRoleTransport:
    """Return the active transport after checking its operation binding."""
    transport = _ROLE_TRANSPORT.get()
    if transport is None or (operation_id is not None and transport.operation_id != operation_id):
        raise LLMConfigError("Owner role operation requires its bound model transport")
    return transport


@contextmanager
def role_transport(transport: ModelRoleTransport) -> Iterator[None]:
    """Bind a role-aware model transport for this execution and restore the prior one on exit."""
    if _ROLE_TRANSPORT.get() is not None or not getattr(transport, "standalone", False) or not callable(getattr(transport, "for_deadline", None)):
        raise LLMConfigError("Owner role transport must be bound once")
    token = _ROLE_TRANSPORT.set(transport)
    try:
        yield
    finally:
        _ROLE_TRANSPORT.reset(token)


def operation_purpose_prefix(operation_id: str) -> str:
    """Derive the stable purpose prefix used to bind model work to an operation."""
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise LLMConfigError("A model call requires an operation ID")
    return "era-operation:" + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()


def _scan_balanced(text: str, start: int) -> str | None:
    """Extract a balanced JSON fragment while respecting quoted strings and escapes."""
    opener = text[start]
    closer = "}" if opener == "{" else "]"
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _extract_json(text: str) -> Any:
    """Extract one unambiguous JSON object or array from a model response."""
    if text is None:  # Reject an empty model reply.
        raise LLMJSONError("Model returned no JSON content", reason="missing_content")
    if not isinstance(text, str):
        raise LLMJSONError("Model content is not text", reason="non_text_content")
    text = text.strip()
    # Parse the complete response first: Markdown fences inside JSON string
    # values are model content, not wrappers around the response.
    try:
        value = json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float, object_pairs_hook=_unique_keys)
        if not isinstance(value, (dict, list)):
            raise LLMJSONError("Model JSON must be an object or array", reason="invalid_root")
        return value
    except (ValueError, RecursionError):
        pass
    fence = re.fullmatch(r"```(?:json)?\s*(.+?)\s*```", text, re.S | re.I)
    if fence:
        text = fence.group(1).strip()
    match = _JSON_OPEN.search(text)
    value = None
    while match is not None:
        start = match.start()
        frag = _scan_balanced(text, start)
        if frag is None:
            raise LLMJSONError("Model response contains incomplete JSON", reason="incomplete_json")
        try:
            candidate = json.loads(frag, parse_constant=_reject_constant, parse_float=_finite_float, object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError):
            # Plain bracketed labels are common in prose. Reject malformed
            # data structures instead of extracting an object nested in one.
            if not re.fullmatch(r"\[[^\W\d][\w .:/-]{0,95}\]", frag):
                raise LLMJSONError("Model response contains invalid JSON", reason="invalid_json") from None
        else:
            if value is not None:
                raise LLMJSONError("Model response contains multiple JSON values")
            value = candidate
        offset = start + len(frag)
        match = _JSON_OPEN.search(text, offset)
    if value is None:
        raise LLMJSONError("Model response contains no JSON object or array", reason="no_json")
    return value


_JSON_OPEN = re.compile(r"[\[{]")


def _finite_float(text: str) -> float:
    result = float(text)
    if not math.isfinite(result):
        raise ValueError("Non-finite JSON number")
    return result


def _reject_constant(value: str) -> Never:
    raise ValueError("Non-finite JSON number")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _extract_object(raw: str) -> dict:
    result = _extract_json(raw)
    if not isinstance(result, dict):
        raise LLMJSONError("Expected a JSON object for this operation", reason="object_required")
    return result


def _extract_strict_object(raw: str) -> dict:
    """One complete JSON document. No envelope unwrapping or prose recovery."""
    if not isinstance(raw, str):
        raise LLMJSONError("Model content is not text", reason="non_text_content")
    try:
        result = json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, TypeError, RecursionError):
        raise LLMJSONError("Model response contains invalid JSON", reason="invalid_json") from None
    if not isinstance(result, dict):
        raise LLMJSONError("Expected a JSON object for this operation", reason="object_required")
    return result


def _usage(data: object) -> tuple[int | None, int | None, float | None]:
    usage = parse_usage(data.get("usage") if isinstance(data, dict) else None) or {}
    cost = usage.get("cost")
    return usage.get("prompt_tokens"), usage.get("completion_tokens"), None if cost is None else float(cost)


def _attempt_start(row: dict) -> None:
    try:
        from ..storage import database as db

        with db.independent_transaction() as c:
            db.write_telemetry(c, "llm_attempts", row)
    except Exception:
        # Persist the attempt before the adapter can dispatch it.
        raise LLMTelemetryError("Cannot persist LLM attempt before dispatch") from None


def _attempt_end(
    attempt_id: str,
    *,
    started: float,
    data: dict | None = None,
    error: LLMError | None = None,
    status_code: int | None = None,
    transport_meta: dict | None = None,
) -> None:
    prompt, completion, cost = _attempt_usage(data, transport_meta)
    observed = parse_usage((data or {}).get("usage")) or {}
    try:
        from ..storage import database as db

        with db.independent_transaction(atomic_stage=True) as c:
            db.write_telemetry(
                c,
                "llm_attempts",
                dict(
                    finished_at=time.time(),
                    elapsed_s=max(0, time.monotonic() - started),
                    status="failed" if error else "completed",
                    error_type=error.error_type if error else "",
                    status_code=status_code,
                    net_loss=int(error.net_loss) if error else 0,
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    total_tokens=observed.get("total_tokens"),
                    usage_invalid=int(bool(observed.get("usage_invalid"))),
                    cost_usd=cost,
                ),
                attempt_id=attempt_id,
            )
            if data is not None:
                # Store response metadata in the same transaction as the attempt.
                db.write_telemetry(c, "events", dict(at=time.time(), kind="llm.response_meta", ref=attempt_id, detail=json.dumps(_response_metadata(data))))
            if transport_meta is not None:
                db.write_telemetry(c, "events", dict(at=time.time(), kind="llm.transport_meta", ref=attempt_id, detail=json.dumps(transport_meta)))
    except Exception:
        raise LLMTelemetryError("Cannot persist LLM attempt result") from None


def _attempt_usage(data: dict | None, transport_meta: dict | None = None) -> tuple[int | None, int | None, float | None]:
    if transport_meta and transport_meta.get("usage_source") == "transport_not_dispatched":
        return 0, 0, 0.0
    return _usage(data)


def _response_metadata(data: object) -> dict:
    choices = data.get("choices") if isinstance(data, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    reason = choice.get("finish_reason")
    allowed = ("stop", "length", "content_filter", "tool_calls", "function_call", "error")
    reason = reason if isinstance(reason, str) and reason in allowed else ("missing" if reason is None else "other")
    message = choice.get("message")
    raw = message.get("content") if isinstance(message, dict) else None
    # surrogatepass makes diagnostics safe even for a malformed Unicode string
    # decoded from the HTTP envelope; the hash covers the original code points.
    encoded = raw.encode("utf-8", errors="surrogatepass") if isinstance(raw, str) else None
    generation_id = data.get("id") if isinstance(data, dict) else None
    generation_id = generation_id if isinstance(generation_id, str) and re.fullmatch(r"(?:gen|chatcmpl)-[A-Za-z0-9_-]{1,180}", generation_id) else None
    return {
        "finish_reason": reason,
        "generation_id": generation_id,
        "raw_chars": len(raw) if isinstance(raw, str) else None,
        "raw_utf8_bytes": len(encoded) if encoded is not None else None,
        "raw_sha256": hashlib.sha256(encoded).hexdigest() if encoded is not None else None,
    }


JSON_OBJECT_INSTRUCTION = "\nReturn exactly one valid JSON object. No markdown or text outside JSON."


def _strict_response_format(value: object) -> dict:
    """Validate and copy an explicit, operation-scoped strict schema envelope."""
    try:
        if not isinstance(value, dict) or set(value) != {"type", "json_schema"} or value["type"] != "json_schema":
            raise ValueError()
        body = value["json_schema"]
        if (
            not isinstance(body, dict)
            or set(body) != {"name", "strict", "schema"}
            or body["strict"] is not True
            or not isinstance(body["name"], str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", body["name"]) is None
        ):
            raise ValueError()
        schema = body["schema"]
        if (
            not isinstance(schema, dict)
            or schema.get("type") != "object"
            or schema.get("additionalProperties") is not False
            or not isinstance(schema.get("properties"), dict)
            or not isinstance(schema.get("required"), list)
            or set(schema["required"]) != set(schema["properties"])
        ):
            raise ValueError()
        from .codex_schema import compiled_schema

        compiled_schema(json.dumps(schema, sort_keys=True, allow_nan=False))
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (ValueError, TypeError, KeyError):
        raise LLMConfigError("Invalid operation-scoped strict response schema") from None


def _content(data: object) -> str:
    if not isinstance(data, dict):
        raise LLMSchemaError("Chat Completions envelope must be an object")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise LLMSchemaError("Chat Completions choices are missing or invalid")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        raise LLMSchemaError("Chat Completions message is missing or invalid")
    if "content" not in message:
        raise LLMSchemaError("Chat Completions content field is missing")
    content = message.get("content")
    if content is None or (isinstance(content, str) and not content.strip()):
        if message.get("tool_calls") or message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise LLMSchemaError("Chat Completions did not return the requested text response")
        # Empty content is retryable but is not evidence of a network loss.
        raise LLMError("Chat Completions returned empty content", error_type="empty_content", retryable=True)
    if not isinstance(content, str):
        raise LLMSchemaError("Chat Completions content must be text")
    return content


def _call_standalone_role(
    transport: ModelRoleTransport,
    model: str,
    system: str,
    user: str,
    temperature: float,
    response_format: dict | None,
) -> str:
    """One durable owner call; optional usage is not a completion condition."""
    scope = current_scope()
    if scope is None or scope.financial_enforcement:
        raise LLMConfigError("Standalone owner calls require a non-monetary operation scope")
    if not isinstance(system, str) or not isinstance(user, str) or type(temperature) not in (int, float) or not math.isfinite(temperature):
        raise LLMConfigError("Invalid owner model request")
    strict = _strict_response_format(response_format) if response_format is not None else {"type": "json_object"}
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system + JSON_OBJECT_INSTRUCTION}, {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": transport.max_output_tokens,
        "response_format": strict,
    }
    reservation = context_token_bound(payload)
    attempt_id = "attempt_" + uuid.uuid4().hex
    purpose = operation_purpose_prefix(scope.operation_id) + ":role:" + attempt_id
    bound = transport.for_deadline(time.time() + scope.remaining_s(), operation_id=scope.operation_id)
    usage_role = bound.preflight(payload, purpose=purpose)
    scope.admit(attempt_id, reservation)
    _LAST_ATTEMPT.set(attempt_id)
    started = time.monotonic()
    row = dict(
        id=attempt_id,
        call_id="call_" + uuid.uuid4().hex,
        attempt=1,
        task_id=scope.task_id,
        execution_id=scope.execution_id,
        operation_id=scope.operation_id,
        borrow_id=scope.borrow_id,
        request_id=scope.request_id,
        phase=scope.phase,
        model=model,
        purpose=usage_role or "unattributed",
        started_at=time.time(),
        token_reservation=reservation,
    )
    try:
        _attempt_start(row)
    except LLMTelemetryError:
        scope.cancel_admission(attempt_id, reservation)
        raise
    data, error, content = None, None, None
    meta = {"usage_source": "standalone_optional", "execution_status": "unknown", "financial_enforcement": False}
    try:
        data = bound.complete(payload, purpose=purpose)
        content = _content(data)
        # A missing optional meter is permitted. A contradictory meter cannot
        # authorize a fact that unlocks an otherwise unavailable card.
        # A nested operation inherits the parent budget phase (typically "work").
        checking_facts = scope.phase == "autonomy_facts" or scope.operation_id.startswith("autonomy-facts:")
        if checking_facts and (parse_usage(data.get("usage")) or {}).get("usage_invalid"):
            raise LLMSchemaError("invalid_usage")
        if complete_text(data) is None:
            raise LLMSchemaError("Owner role requires a complete text response")
        if scope.remaining_s() <= 0:
            raise LLMBudgetError("Owner response arrived after deadline", error_type="deadline")
        meta["execution_status"] = "completed"
        execution = data.get("_era_transport")
        if not isinstance(execution, dict) or "backend" not in execution or (execution.get("model_identity_verified") is True and "model" not in execution):
            raise LLMSchemaError("Invalid model transport metadata")
        # An HTTP response can omit the model even when a model was requested.
        # OpenRouter reports its upstream provider, Codex its native modelProvider.
        meta["model_route"] = {
            "backend": execution["backend"],
            "provider": execution.get("actual_provider"),
            "model": execution["model"] if execution.get("model_identity_verified") is True else None,
        }
        if response_format is not None:
            from .codex_schema import check_local

            parsed = _extract_strict_object(content)
            validation = strict
            if checking_facts:
                # Request v2 only. A host that still emits v1 must match its entire closed
                # schema and pass the same evidence checks. Never reinterpret malformed v2.
                from ..foundation.task_fact_protocol import TASK_FACT_SCHEMA, task_fact_response_format

                if parsed.get("schema") == TASK_FACT_SCHEMA and strict == task_fact_response_format():
                    validation = task_fact_response_format(legacy=True)
            check_local(parsed, validation["json_schema"]["schema"])
    except Exception as exc:
        from .model_transport import ModelTransportError

        if isinstance(exc, LLMError):
            error = exc
        elif isinstance(exc, ModelTransportError) and exc.code == "model_http_status":
            status = exc.evidence.get("http_status")
            error = LLMError(
                "Provider rejected the request",
                error_type="rate_limit" if status == 429 else "http_error",
                status_code=status,
                provider_code=exc.evidence.get("provider_code"),
            )
        elif isinstance(exc, ModelTransportError) and exc.code not in ("model_http_failed", "model_deadline_exceeded"):
            error = LLMSchemaError("Model adapter rejected the request or response")
        else:
            error = LLMNetworkError("Owner model request interrupted; no automatic replay")
        measured = getattr(exc, "evidence", {}).get("usage")
        if isinstance(measured, dict):
            data = {"usage": measured}
        if bound.execution_completed:
            data = bound.completed_response
            meta.update(execution_status="completed", delivery_status="rejected")
        elif not bound.dispatch_started:
            meta.update(usage_source="transport_not_dispatched", execution_status="not_dispatched")
    try:
        _attempt_end(attempt_id, started=started, data=data, error=error, status_code=error.status_code if error else None, transport_meta=meta)
    finally:
        # Release the reservation even when the attempt result cannot be persisted.
        if not bound.dispatch_started:
            scope.cancel_admission(attempt_id, reservation)
        else:
            observed = parse_usage((data or {}).get("usage")) or {}
            scope.finish(
                reservation,
                *_usage(data),
                attempt_id=attempt_id,
                execution_completed=bound.execution_completed,
                total_tokens=observed.get("total_tokens"),
                usage_invalid=bool(observed.get("usage_invalid")),
            )
    if error is not None:
        raise error from None
    if data is None or content is None:
        raise LLMSchemaError("Missing model response")
    _log_usage(model, system, data.get("usage") or {})
    return content


def _call_model(
    model: str,
    system: str,
    user: str,
    temperature: float = 0.2,
    *,
    response_format: dict | None = None,
) -> str:
    transport = require_role_transport()
    return _call_standalone_role(transport, model, system, user, temperature, response_format)


def _purpose_of(system: str) -> str:
    """Locate the role marker throughout the prompt, including after a prepended mindset."""
    m = re.search(r"\[([А-ЯA-Z][^\]]{1,29})\]", system)
    return m.group(1) if m else "прочее"


def _log_usage(model: str, system: str, usage: object) -> None:
    """Record model-reported prices where available."""
    prompt, completion, cost = _usage({"usage": usage})
    if cost is None:
        return
    try:
        from ..storage import database as db

        tier = "strong" if model == config.role_models().strong else "fast"
        with db.independent_transaction() as c:
            db.write_telemetry(
                c,
                "llm_calls",
                dict(
                    id=db.new_id("llm"),
                    at=db.now(),
                    tier=tier,
                    model=model,
                    purpose=_purpose_of(system),
                    prompt_tokens=prompt or 0,
                    completion_tokens=completion or 0,
                    cost=cost,
                ),
            )
    except Exception as exc:  # noqa: BLE001
        # Price telemetry is optional; a write failure must not reject a completed answer.
        logging.getLogger(__name__).warning("model usage telemetry not recorded: %s", type(exc).__name__)


class JsonOptions(TypedDict, total=False):
    temperature: float
    model: str
    repair_json: bool
    response_format: dict | None


@contextmanager
def model_role(role: ModelRole) -> Iterator[None]:
    """Bind the calling component's role to every model call made inside the block."""
    token = active_role.set(role)
    try:
        yield
    finally:
        active_role.reset(token)


def role_model(role: ModelRole, tier: str, system: str) -> str:
    """Return the model that ask_role_json would dispatch for this role."""
    with model_role(role):
        return require_role_transport().model_for(tier, "", system)


def ask_role_json(role: ModelRole, tier: str, system: str, user: str, **options: Unpack[JsonOptions]) -> dict:
    """Keep the caller's role throughout dispatch, accounting, and optional JSON repair."""
    with model_role(role):
        return ask_json(tier, system, user, **options)


def ask_json(
    tier: str, system: str, user: str, temperature: float = 0.2, model: str = "", *, repair_json: bool = True, response_format: dict | None = None
) -> dict:
    """Request a JSON object. Strict-schema operations make a single semantic call."""
    if type(repair_json) is not bool:
        raise ValueError("repair_json must be boolean")
    if response_format is not None:
        response_format = _strict_response_format(response_format)
        if repair_json:
            raise LLMConfigError("Strict schema operations require repair_json=False")
    from ..foundation import worker_frame

    user = worker_frame.attach(user, getattr(current_scope(), "task_id", None))
    transport = require_role_transport()
    model = transport.model_for(tier, model, system)
    raw = _call_model(model, system, user, temperature, response_format=response_format)
    try:
        return _extract_strict_object(raw) if response_format is not None else _extract_object(raw)
    except LLMJSONError as error:
        _mark_json_failure(error)
        if not repair_json:
            raise
    from ..storage import database as db

    db.log("llm.json-repair", model, {"purpose": _purpose_of(system)})
    raw = _call_model(model, system, user, temperature=0.0)
    try:
        return _extract_object(raw)
    except LLMJSONError as error:
        _mark_json_failure(error)
        raise


def _mark_json_failure(error: LLMJSONError) -> None:
    scope = current_scope()
    attempt_id = _LAST_ATTEMPT.get()
    if not scope or not attempt_id or attempt_id not in scope.budget.reservations:
        return
    try:
        from ..storage import database as db

        detail = {"json_error_reason": error.reason}
        with db.independent_transaction() as c:
            db.write_telemetry(c, "llm_attempts", dict(status="failed", error_type="model_json"), attempt_id=attempt_id)
            db.write_telemetry(c, "events", dict(at=time.time(), kind="llm.json_failure", ref=attempt_id, detail=json.dumps(detail)))
    except Exception:
        raise LLMTelemetryError("Cannot persist model JSON failure") from None
