"""Typed, public-safe LLM failures. Never retain provider bodies or URLs."""

from __future__ import annotations


class LLMError(RuntimeError):
    error_type = "llm_error"
    retryable = False
    net_loss = False

    def __init__(
        self,
        message: str = "LLM call failed",
        *,
        error_type: str = "",
        retryable: bool | None = None,
        net_loss: bool | None = None,
        status_code: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        super().__init__(message)
        if error_type:
            self.error_type = error_type
        if retryable is not None:
            self.retryable = retryable
        if net_loss is not None:
            self.net_loss = net_loss
        self.status_code = status_code
        self.provider_code = provider_code


class LLMNetworkError(LLMError):
    error_type = "network"
    retryable = True
    net_loss = True


class LLMConfigError(LLMError):
    error_type = "configuration"


class LLMSchemaError(LLMError):
    error_type = "response_schema"


class LLMJSONError(LLMSchemaError):
    error_type = "model_json"

    def __init__(self, message: str, *, reason: str = "invalid_json") -> None:
        super().__init__(message)
        self.reason = reason


class LLMBudgetError(LLMError):
    error_type = "budget"


class LLMAdmissionError(LLMBudgetError):
    """A local scope guard refused the next attempt before dispatch/logging.

    This says nothing about earlier attempts; terminal mutation aborts also
    require complete, known usage for all earlier work.
    """


class LLMTelemetryError(LLMError):
    error_type = "telemetry"


def strict_bool(value: object, field: str = "value") -> bool:
    """Only JSON booleans are decisions; strings/numbers/null fail closed."""
    if type(value) is not bool:
        raise LLMSchemaError("Expected a JSON boolean", error_type="boolean_schema")
    return value


def redact_error(exc: BaseException) -> str:
    """Safe even for arbitrary exceptions containing credentials and prompts."""
    if isinstance(exc, LLMError):
        # Do not trust the exception's message, including external subclasses.
        allowed = {
            "llm_error",
            "network",
            "timeout",
            "configuration",
            "http_error",
            "rate_limit",
            "provider_error",
            "response_schema",
            "model_json",
            "boolean_schema",
            "empty_content",
            "budget",
            "telemetry",
            "deadline",
            "call_limit",
            "token_limit",
            "cost_limit",
            "invalid_usage",
        }
        code = exc.error_type if exc.error_type in allowed else "llm_error"
        return f"LLM failure ({code})"
    return "Operation failed; inspect the local diagnostic category"
