"""Error type and request, response and usage helpers shared by the model transports."""

from __future__ import annotations
from collections.abc import Callable

from copy import deepcopy
import json
import math
import time
from typing import Any


from .model_configuration import DEFAULT_MAX_REQUEST_BYTES, DEFAULT_MAX_RESPONSE_BYTES, DEFAULT_REQUEST_TIMEOUT_S, MAX_TRANSPORT_BYTES
from ..foundation.failure_codes import CodedFailure
from ..foundation.runtime_io import canonical


class ModelTransportError(CodedFailure):
    def __init__(
        self,
        code: str,
        *,
        backend: str | None = None,
        model: str | None = None,
        dispatch_started: bool = False,
        evidence: dict | None = None,
        private_evidence: dict | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.dispatch_started = dispatch_started
        # Only owner-side private evidence files may serialize these details.
        # The exception text and public .evidence deliberately exclude them.
        self.private_evidence = deepcopy(private_evidence)
        self.evidence = {
            **(evidence or {}),
            "backend": backend,
            "model": model,
            "status": "unknown" if dispatch_started else "not_dispatched",
            "dispatch_started": dispatch_started,
            "cost_usd": (evidence or {}).get("cost_usd"),
        }


def unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    """Decode data only when each key is unambiguous, also in nested objects."""
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate_response_field")
    return result


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _active(deadline: float, is_active: Callable[[], bool]) -> None:
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise ModelTransportError("model_deadline_required")
    if time.time() >= deadline:
        raise ModelTransportError("model_deadline_exceeded")
    if not callable(is_active) or is_active() is not True:
        raise ModelTransportError("model_operation_cancelled")
    if time.time() >= deadline:
        raise ModelTransportError("model_deadline_exceeded")


def _request(value: object, maximum: int) -> dict:
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("model"), str)
        or not value["model"].strip()
        or len(value["model"]) > 512
        or not isinstance(value.get("messages"), list)
        or not value["messages"]
    ):
        raise ModelTransportError("invalid_model_request")
    for message in value["messages"]:
        if (
            not isinstance(message, dict)
            or set(message) != {"role", "content"}
            or message["role"] not in {"system", "developer", "user", "assistant"}
            or not isinstance(message["content"], str)
        ):
            raise ModelTransportError("invalid_model_messages")
    if type(value.get("max_tokens")) is not int or value["max_tokens"] <= 0:
        raise ModelTransportError("model_output_limit_required")
    result = {key: deepcopy(value[key]) for key in ("model", "messages", "max_tokens", "temperature", "response_format", "reasoning_effort") if key in value}
    if "temperature" in result and (type(result["temperature"]) not in (int, float) or not math.isfinite(result["temperature"])):
        raise ModelTransportError("invalid_model_temperature")
    if len(_json(result).encode("utf-8")) > maximum:
        raise ModelTransportError("model_request_too_large")
    return result


def parse_usage(value: object) -> dict[str, Any] | None:
    """Retain valid supplied measurements, without manufacturing zero usage/cost."""
    if not isinstance(value, dict):
        return None
    output = {
        key: value[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens") if type(value.get(key)) is int and 0 <= value[key] <= 2147483647
    }
    if value.get("usage_invalid") is True or any(value.get(k) is not None and k not in output for k in ("prompt_tokens", "completion_tokens", "total_tokens")):
        output["usage_invalid"] = True
    if "total_tokens" in output:
        part = output.get("prompt_tokens", 0) + output.get("completion_tokens", 0)
        if part > output["total_tokens"] or ("prompt_tokens" in output and "completion_tokens" in output and part != output["total_tokens"]):
            output["usage_invalid"] = True
    cost = value.get("cost")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        try:
            if math.isfinite(cost) and cost >= 0:
                output["cost"] = cost
        except OverflowError:
            pass
    return output or None


def single_choice(response: object) -> dict | None:
    """Return the only choice of a Chat Completions envelope, if it has exactly one."""
    choices = response.get("choices") if isinstance(response, dict) else None
    if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict):
        return choices[0]
    return None


def complete_text(response: object) -> str | None:
    """Return the text of one finished, tool-free assistant reply, or None."""
    choice = single_choice(response)
    if choice is None or not isinstance(response, dict) or response.get("error") is not None or choice.get("error") is not None:
        return None
    message = choice.get("message")
    if (
        not isinstance(message, dict)
        or any(part.get("status", "completed") != "completed" or part.get("incomplete_details") is not None for part in (response, choice, message))
        or type(choice.get("index", 0)) is not int
        or choice.get("index", 0) != 0
        or choice.get("delta") is not None
        or choice.get("finish_reason") != "stop"
        or message.get("error") is not None
        or choice.get("native_finish_reason")
        not in (None, "stop", "end_turn", "stop_sequence", "STOP", "eos", "eos_token", "completed", "finish", "stop_sequence_reached")
        or message.get("role") != "assistant"
        or message.get("tool_calls") not in (None, [])
        or message.get("function_call") is not None
        or message.get("refusal")
        or not isinstance(message.get("content"), str)
        or not message["content"].strip()
    ):
        return None
    return message["content"]


def confirmed_metadata(response: dict, *, backend: object, model: object) -> dict | None:
    """Return transport metadata when it confirms a completed reply of this backend and model."""
    metadata = response.get("_era_transport", {})
    if (
        not isinstance(metadata, dict)
        or metadata.get("status") != "completed"
        or metadata.get("backend") != backend
        or metadata.get("model") != model
        or response.get("model", model) != model
    ):
        return None
    return metadata


_OPENAI_UNSUPPORTED_SCHEMA_KEYWORDS = frozenset({"maxProperties", "pattern"})


_SCHEMA_NAME_MAPS = frozenset({"properties", "$defs", "definitions"})


def _openai_strict_schema(value: object, *, names: bool = False) -> object:
    """Drop keywords that OpenAI strict structured outputs reject or cannot compile.

    Only the copy sent to the provider changes. The reply is still checked locally against the original schema.
    In a `properties` map the keys are field names, so they are kept.
    """
    if isinstance(value, dict):
        return {
            key: _openai_strict_schema(item, names=not names and key in _SCHEMA_NAME_MAPS)
            for key, item in value.items()
            if names or key not in _OPENAI_UNSUPPORTED_SCHEMA_KEYWORDS
        }
    if isinstance(value, list):
        return [_openai_strict_schema(item) for item in value]
    return value


def context_token_bound(request: dict) -> int:
    """Conservative context use: one token per request byte, 64 per message, plus the output allowance."""
    return len(canonical(request).encode("utf-8")) + 64 * len(request["messages"]) + request["max_tokens"]


def _provider_name(value: object) -> str | None:
    if isinstance(value, str) and value.strip() and len(value) <= 128:
        if all(char.isalnum() or char in " ._+-()&/" for char in value):
            return value.strip()
    return None


def _response(
    raw: object,
    *,
    backend: str,
    model: str,
    started: float,
    metadata: dict | None = None,
) -> dict:
    usage = parse_usage(raw.get("usage")) if isinstance(raw, dict) else None
    cost = (usage or {}).get("cost")
    evidence = {"usage": usage, "cost_usd": cost}
    text = complete_text(raw)
    if text is None or not isinstance(raw, dict):
        raise ModelTransportError("model_response_not_complete", backend=backend, model=model, dispatch_started=True, evidence=evidence)
    reported = raw.get("model")
    if reported is not None and reported != model:
        raise ModelTransportError("model_identity_mismatch", backend=backend, model=model, dispatch_started=True, evidence=evidence)
    # Era never counts provider-side attempts; the key records that they are unknown.
    result = {
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "model": model,
        "_era_transport": {
            "backend": backend,
            "model": model,
            "status": "completed",
            "physical_attempts": None,
            "elapsed_s": max(0.0, time.time() - started),
            "automatic_retries": 0,
            **(metadata or {}),
            "cost_usd": cost,
        },
    }
    if isinstance(raw.get("id"), str):
        result["id"] = raw["id"]
    if usage is not None:
        result["usage"] = usage
    return result


def _transport_limits(options: dict, config: dict) -> tuple[int, int, float]:
    request_bytes = options.get("max_request_bytes", DEFAULT_MAX_REQUEST_BYTES)
    response_bytes = options.get("max_response_bytes", DEFAULT_MAX_RESPONSE_BYTES)
    timeout = options.get("timeout_s", config.get("request_timeout_s", DEFAULT_REQUEST_TIMEOUT_S))
    if (
        any(type(n) is not int or not 1 <= n <= MAX_TRANSPORT_BYTES for n in (request_bytes, response_bytes))
        or type(timeout) not in (int, float)
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ModelTransportError("model_transport_limits_invalid")
    return request_bytes, response_bytes, timeout
