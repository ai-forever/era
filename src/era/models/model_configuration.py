"""Owner-selected standalone model settings; validation never contacts a provider."""

from copy import deepcopy
import re
from urllib.parse import urlsplit
from collections.abc import Mapping
from typing import Any, NotRequired, TypedDict

from .model_proxy import validate_proxy_options
from .model_registry import backend_names, registered_provider


class RoleSelection(TypedDict):
    model: str
    reasoning_effort: NotRequired[str]


class ModelSettings(TypedDict):
    model_backend: str | None
    provider_config: dict[str, object]
    role_models: dict[str, RoleSelection]
    fa_model: str | None
    context_tokens: int | None
    max_output_tokens: int | None
    request_timeout_s: float


DEFAULT_REQUEST_TIMEOUT_S = 600
DEFAULT_MAX_REQUEST_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_TRANSPORT_BYTES = 64 * 1024 * 1024
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
ROLES = ("fa", "worker", "verifier", "reviser", "judge", "condense")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_CHAT_URL = OPENROUTER_BASE_URL + "/chat/completions"
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def is_https_endpoint(endpoint: str) -> bool:
    """Whether an endpoint is a plain HTTPS URL without credentials, query or fragment."""
    try:
        parsed = urlsplit(endpoint)
        return bool(
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and (parsed.port is None or 1 <= parsed.port <= 65535)
        )
    except ValueError:
        return False


def is_env_name(value: object) -> bool:
    """Return whether a value is a valid environment variable name."""
    return isinstance(value, str) and _ENV_NAME.fullmatch(value) is not None


def _text(value: object, label: str, maximum: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ValueError("invalid_" + label)
    return value


def openrouter_provider_routes(provider: Mapping[str, object], backend: str) -> dict[str, list[str]]:
    """Explicit owner routing only; no model or fallback policy changes."""
    routes = {}
    for field, parameter in (("provider_only", "only"), ("provider_order", "order")):
        if field not in provider:
            continue
        if backend != "openrouter":
            raise ValueError("provider_routing_requires_openrouter")
        values = provider[field]
        if (
            not isinstance(values, list)
            or not 1 <= len(values) <= 32
            or any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", value) for value in values)
            or len({value.casefold() for value in values}) != len(values)
        ):
            raise ValueError("invalid_" + field)
        routes[parameter] = list(values)
    return routes


OMITTABLE_PARAMETERS = frozenset({"temperature"})


def omitted_request_parameters(provider: Mapping[str, object]) -> dict[str, frozenset[str]]:
    """Per-model request parameters that the endpoint rejects, for example `temperature` on reasoning-only models.

    The owner declares them explicitly: `{"omit_parameters": {"<model>": ["temperature"]}}`.
    """
    if "omit_parameters" not in provider:
        return {}
    value = provider["omit_parameters"]
    if (
        not isinstance(value, dict)
        or len(value) > 32
        or any(not isinstance(model, str) or not model.strip() or len(model) > 512 for model in value)
        or any(
            not isinstance(names, list) or not names or len(set(names)) != len(names) or any(name not in OMITTABLE_PARAMETERS for name in names)
            for names in value.values()
        )
    ):
        raise ValueError("invalid_omit_parameters")
    return {model: frozenset(names) for model, names in value.items()}


def normalize_model_configuration(config: Mapping[str, Any], *, allow_incomplete: bool = False) -> ModelSettings:
    """Return only model settings. Model/account availability is not inferred.

    Configure each backend explicitly. Offline setup permits unselected models.
    """
    context, output = config.get("context_tokens"), config.get("max_output_tokens")
    if any(type(v) is not int or v <= 0 for v in (context, output) if v is not None):
        raise ValueError("invalid_model_context_or_output_limit")
    if context is not None and output is not None and context <= output:
        raise ValueError("model_context_has_no_input_room")
    backend = config.get("model_backend")
    if backend not in backend_names():
        if backend is None and allow_incomplete:
            if config.get("provider_config") or config.get("role_models") or config.get("fa_model"):
                raise ValueError("model_backend_required")
            return {
                "model_backend": None,
                "provider_config": {},
                "role_models": {},
                "fa_model": None,
                "context_tokens": config.get("context_tokens"),
                "max_output_tokens": config.get("max_output_tokens"),
                "request_timeout_s": DEFAULT_REQUEST_TIMEOUT_S,
            }
        raise ValueError("model_backend_required")
    provider = deepcopy(config.get("provider_config", {}))
    if not isinstance(provider, dict):
        raise ValueError("invalid_provider_config")
    common = {"timeout_s", "max_request_bytes", "max_response_bytes", "reasoning_effort"}
    openrouter_provider_routes(provider, backend)
    extension = registered_provider(backend)
    if extension is not None:
        permitted = common | extension.option_names
    elif backend == "codex":
        permitted = common | {"codex_executable", "codex_home", "codex_use_existing_login", "codex_reuse_process"}
    else:
        permitted = common | {"base_url", "api_key_env", "proxy_url", "proxy_env", "omit_parameters"}
        omitted_request_parameters(provider)
    if backend == "openrouter":
        permitted |= {"provider_only", "provider_order"}
    if set(provider) - permitted:
        raise ValueError("unsupported_provider_config_fields")
    timeout = provider.setdefault("timeout_s", config.get("request_timeout_s", DEFAULT_REQUEST_TIMEOUT_S))
    if type(timeout) not in (int, float) or not 0 < timeout <= 3300:
        raise ValueError("invalid_request_timeout")
    for key, default in (("max_request_bytes", DEFAULT_MAX_REQUEST_BYTES), ("max_response_bytes", DEFAULT_MAX_RESPONSE_BYTES)):
        value = provider.setdefault(key, default)
        if type(value) is not int or not 1024 <= value <= MAX_TRANSPORT_BYTES:
            raise ValueError("invalid_" + key)
    if provider.get("reasoning_effort") is not None and provider["reasoning_effort"] not in EFFORTS:
        raise ValueError("invalid_reasoning_effort")
    if extension is not None:
        if extension.validate_options is not None:
            extension.validate_options(deepcopy(provider))
    elif backend == "codex":
        if "codex_reuse_process" in provider and type(provider["codex_reuse_process"]) is not bool:
            raise ValueError("invalid_codex_reuse_process")
        if "codex_use_existing_login" in provider and type(provider["codex_use_existing_login"]) is not bool:
            raise ValueError("invalid_codex_use_existing_login")
        _text(provider.setdefault("codex_executable", "codex"), "codex_executable", 4096)
        if "codex_home" in provider:
            from pathlib import Path

            _text(provider["codex_home"], "codex_home", 4096)
            if not Path(provider["codex_home"]).is_absolute():
                raise ValueError("absolute_codex_home_required")
    else:
        validate_proxy_options(provider)
        if backend == "openrouter":
            provider.setdefault("base_url", OPENROUTER_BASE_URL)
            provider.setdefault("api_key_env", "OPENROUTER_API_KEY")
        endpoint = provider.get("base_url")
        if endpoint is not None or not allow_incomplete:
            endpoint = _text(endpoint, "provider_base_url", 4096)
            if not is_https_endpoint(endpoint):
                raise ValueError("https_provider_base_url_required")
            if backend == "openrouter" and endpoint.rstrip("/") not in {OPENROUTER_BASE_URL, OPENROUTER_CHAT_URL}:
                raise ValueError("invalid_openrouter_base_url")
        key_env = provider.get("api_key_env")
        if (key_env is not None or not allow_incomplete) and not is_env_name(key_env):
            raise ValueError("api_key_env_name_required")
    roles = deepcopy(config.get("role_models", {}))
    if not isinstance(roles, dict) or set(roles) - set(ROLES):
        raise ValueError("invalid_role_models")
    if not roles.get("fa") and config.get("fa_model"):
        roles["fa"] = {"model": config["fa_model"]}
    if backend == "codex":
        roles.setdefault("fa", {"model": "gpt-6-astra", "reasoning_effort": "ultra"})
        roles.setdefault("worker", {"model": "gpt-6.1-sol", "reasoning_effort": "medium"})
        for role, model, effort in (("fa", "gpt-6-astra", "ultra"), ("worker", "gpt-6.1-sol", "medium")):
            if isinstance(roles.get(role), dict) and roles[role].get("model") == model:
                roles[role].setdefault("reasoning_effort", effort)
    for role, choice in roles.items():
        if not isinstance(choice, dict) or set(choice) - {"model", "reasoning_effort"}:
            raise ValueError("invalid_role_model")
        _text(choice.get("model"), "role_model")
        if backend == "codex" and not (choice.get("reasoning_effort") or provider.get("reasoning_effort")):
            choice["reasoning_effort"] = "medium"
        if "reasoning_effort" in choice and choice["reasoning_effort"] not in EFFORTS:
            raise ValueError("invalid_reasoning_effort")
    if not roles.get("fa") and not allow_incomplete:
        raise ValueError("fa_model_required")
    if roles.get("fa"):
        for role in ("verifier", "reviser", "judge", "condense"):
            roles.setdefault(role, deepcopy(roles["fa"]))
    if (context is None or output is None) and not allow_incomplete:
        raise ValueError("explicit_model_context_and_output_limits_required")
    return {
        "model_backend": backend,
        "provider_config": provider,
        "role_models": roles,
        "fa_model": roles.get("fa", {}).get("model"),
        "context_tokens": context,
        "max_output_tokens": output,
        "request_timeout_s": timeout,
    }
