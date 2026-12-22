"""Tests for the era.models layer — configuration, registry and timings.

Tested modules:
  - model_configuration: normalize_model_configuration(), is_https_endpoint(),
    is_env_name(), openrouter_provider_routes()
  - model_registry: backend_names(), registered_provider(), use_model_provider()
  - model_timings: safe_stage_timings(), StageTimings
"""

from __future__ import annotations

import pytest
import time
from typing import Any

# ---------------------------------------------------------------------------
# model_configuration
# ---------------------------------------------------------------------------

from era.models.model_configuration import (
    normalize_model_configuration,
    is_https_endpoint,
    is_env_name,
    openrouter_provider_routes,
    DEFAULT_REQUEST_TIMEOUT_S,
    OPENROUTER_BASE_URL,
)


class TestIsHttpsEndpoint:
    @pytest.mark.parametrize(
        "url,expected",
        [
            ("https://api.openai.com/v1", True),
            ("https://openrouter.ai/api/v1/chat/completions", True),
            ("http://api.openai.com/v1", False),
            ("https://user:pass@api.openai.com/v1", False),
            ("https://api.openai.com/v1?query=1", False),
            ("https://api.openai.com/v1#frag", False),
            ("not-a-url", False),
            ("", False),
        ],
    )
    def test_is_https_endpoint(self, url: str, expected: bool) -> None:
        assert is_https_endpoint(url) == expected


class TestIsEnvName:
    @pytest.mark.parametrize(
        "value,expected",
        [
            ("OPENROUTER_API_KEY", True),
            ("ERA_LLM_API_KEY", True),
            ("A" * 128, True),
            ("", False),
            ("123abc", False),
            ("a" * 129, False),
            (None, False),
            (42, False),
        ],
    )
    def test_is_env_name(self, value: Any, expected: bool) -> None:
        assert is_env_name(value) == expected


class TestNormalizeModelConfiguration:
    def test_minimal_incomplete(self) -> None:
        config = {}
        result = normalize_model_configuration(config, allow_incomplete=True)
        assert result["model_backend"] is None
        assert result["role_models"] == {}

    def test_incomplete_backend_required(self) -> None:
        config = {"provider_config": {"base_url": "https://example.com"}}
        with pytest.raises(ValueError, match="model_backend_required"):
            normalize_model_configuration(config)

    def test_invalid_backend(self) -> None:
        config = {"model_backend": "nonexistent"}
        with pytest.raises(ValueError, match="model_backend_required"):
            normalize_model_configuration(config, allow_incomplete=False)

    def test_openrouter_basic_config(self) -> None:
        config = {
            "model_backend": "openrouter",
            "provider_config": {
                "base_url": OPENROUTER_BASE_URL,
                "api_key_env": "OPENROUTER_API_KEY",
            },
            "role_models": {"fa": {"model": "gpt-4"}},
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        result = normalize_model_configuration(config)
        assert result["model_backend"] == "openrouter"
        assert result["role_models"]["fa"]["model"] == "gpt-4"
        assert result["context_tokens"] == 128000
        assert result["max_output_tokens"] == 4096
        assert result["request_timeout_s"] == DEFAULT_REQUEST_TIMEOUT_S

    def test_invalid_context_output(self) -> None:
        config = {
            "context_tokens": 4096,
            "max_output_tokens": 5000,
        }
        with pytest.raises(ValueError, match="model_context_has_no_input_room"):
            normalize_model_configuration(config, allow_incomplete=False)

    def test_invalid_timeout(self) -> None:
        config = {
            "model_backend": "openrouter",
            "provider_config": {"base_url": OPENROUTER_BASE_URL, "api_key_env": "KEY", "timeout_s": -1},
            "role_models": {"fa": {"model": "gpt-4"}},
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        with pytest.raises(ValueError, match="invalid_request_timeout"):
            normalize_model_configuration(config)

    def test_invalid_reasoning_effort(self) -> None:
        config = {
            "model_backend": "openrouter",
            "provider_config": {"base_url": OPENROUTER_BASE_URL, "api_key_env": "KEY", "reasoning_effort": "super_max"},
            "role_models": {"fa": {"model": "gpt-4"}},
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        with pytest.raises(ValueError, match="invalid_reasoning_effort"):
            normalize_model_configuration(config)

    def test_invalid_role_models_keys(self) -> None:
        config = {
            "model_backend": "openrouter",
            "provider_config": {"base_url": OPENROUTER_BASE_URL, "api_key_env": "KEY"},
            "role_models": {"invalid_role": {"model": "gpt-4"}},
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        with pytest.raises(ValueError, match="invalid_role_models"):
            normalize_model_configuration(config)

    def test_codex_defaults(self) -> None:
        config = {
            "model_backend": "codex",
            "provider_config": {"codex_executable": "codex"},
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        result = normalize_model_configuration(config)
        assert result["model_backend"] == "codex"
        assert result["role_models"]["fa"]["model"] == "gpt-6-astra"

    def test_codex_invalid_executable(self) -> None:
        config = {
            "model_backend": "codex",
            "provider_config": {"codex_executable": ""},
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        with pytest.raises(ValueError, match="invalid_codex_executable"):
            normalize_model_configuration(config)

    def test_unsupported_provider_fields(self) -> None:
        config = {
            "model_backend": "openrouter",
            "provider_config": {"base_url": OPENROUTER_BASE_URL, "api_key_env": "KEY", "unsupported_opt": "x"},
            "role_models": {"fa": {"model": "gpt-4"}},
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        with pytest.raises(ValueError, match="unsupported_provider_config_fields"):
            normalize_model_configuration(config)

    def test_invalid_provider_config_type(self) -> None:
        config = {
            "model_backend": "openrouter",
            "provider_config": "not_a_dict",
            "context_tokens": 128000,
            "max_output_tokens": 4096,
        }
        with pytest.raises(ValueError, match="invalid_provider_config"):
            normalize_model_configuration(config)


class TestOpenrouterProviderRoutes:
    def test_provider_only(self) -> None:
        provider = {"provider_only": ["openai", "anthropic"]}
        routes = openrouter_provider_routes(provider, "openrouter")
        assert routes == {"only": ["openai", "anthropic"]}

    def test_provider_order(self) -> None:
        provider = {"provider_order": ["openai", "google"]}
        routes = openrouter_provider_routes(provider, "openrouter")
        assert routes == {"order": ["openai", "google"]}

    def test_not_openrouter_raises(self) -> None:
        with pytest.raises(ValueError, match="provider_routing_requires_openrouter"):
            openrouter_provider_routes({"provider_only": ["openai"]}, "codex")

    def test_invalid_format(self) -> None:
        with pytest.raises(ValueError, match="invalid_provider_only"):
            openrouter_provider_routes({"provider_only": "not_list"}, "openrouter")


# ---------------------------------------------------------------------------
# model_registry
# ---------------------------------------------------------------------------

from era.models.model_registry import backend_names, registered_provider, use_model_provider, ModelProvider


class TestModelRegistry:
    def test_backend_names_includes_builtins(self) -> None:
        names = backend_names()
        assert "openrouter" in names
        assert "codex" in names
        assert "openai-compatible" in names

    def test_registered_provider_none_for_builtins(self) -> None:
        assert registered_provider("openrouter") is None

    def test_register_and_use_provider(self) -> None:
        transport_factory = lambda opts: None  # noqa: E731
        provider = ModelProvider(name="my-provider", factory=transport_factory)
        with use_model_provider(provider):
            assert "my-provider" in backend_names()
            assert registered_provider("my-provider") is provider
        # After exit, provider is gone
        assert registered_provider("my-provider") is None

    def test_invalid_provider_name_raises(self) -> None:
        transport_factory = lambda opts: None  # noqa: E731
        provider = ModelProvider(name="UPPERCASE", factory=transport_factory)
        with pytest.raises(ValueError, match="invalid_model_provider_registration"):
            use_model_provider(provider).__enter__()


# ---------------------------------------------------------------------------
# model_timings
# ---------------------------------------------------------------------------

from era.models.model_timings import safe_stage_timings, StageTimings


class TestSafeStageTimings:
    def test_recognized_stages_preserved(self) -> None:
        result = safe_stage_timings({"model_turn": 1.5, "http_client": 0.3})
        assert result == {"model_turn": 1.5, "http_client": 0.3}

    def test_unrecognized_stages_removed(self) -> None:
        result = safe_stage_timings({"unknown_stage": 1.0, "model_turn": 0.5})
        assert "unknown_stage" not in result
        assert result["model_turn"] == 0.5

    def test_negative_values_removed(self) -> None:
        result = safe_stage_timings({"model_turn": -1.0})
        assert result == {}

    def test_non_dict_returns_empty(self) -> None:
        assert safe_stage_timings("not_dict") == {}
        assert safe_stage_timings(None) == {}
        assert safe_stage_timings(42) == {}


class TestStageTimings:
    def test_start_and_snapshot(self) -> None:
        st = StageTimings()
        st.start("rpc_initialize")
        # do some trivial work
        st.start("model_turn")
        snap = st.snapshot()
        assert "rpc_initialize" in snap
        assert "model_turn" in snap
        for val in snap.values():
            assert val >= 0

    def test_snapshot_idempotent(self) -> None:
        st = StageTimings()
        st.start("model_turn")
        snap1 = st.snapshot()
        snap2 = st.snapshot()
        assert snap1 == snap2


# ---------------------------------------------------------------------------
# endpoint-specific request parameters
# ---------------------------------------------------------------------------

from era.models.model_configuration import omitted_request_parameters
from era.models.transport_common import _openai_strict_schema


class TestOmittedRequestParameters:
    def test_default_is_empty(self) -> None:
        assert omitted_request_parameters({}) == {}

    def test_per_model_list(self) -> None:
        assert omitted_request_parameters({"omit_parameters": {"openai/m": ["temperature"]}}) == {"openai/m": frozenset({"temperature"})}

    @pytest.mark.parametrize(
        "value",
        ["temperature", {"m": "temperature"}, {"m": []}, {"m": ["max_tokens"]}, {"": ["temperature"]}, {"m": ["temperature", "temperature"]}],
    )
    def test_invalid(self, value: Any) -> None:
        with pytest.raises(ValueError, match="invalid_omit_parameters"):
            omitted_request_parameters({"omit_parameters": value})

    def _config(self, backend: str, provider: dict) -> dict:
        return {
            "model_backend": backend,
            "provider_config": provider,
            "role_models": {"fa": {"model": "openai/m"}},
            "context_tokens": 100000,
            "max_output_tokens": 4096,
        }

    def test_accepted_by_http_backends(self) -> None:
        settings = normalize_model_configuration(self._config("openrouter", {"api_key_env": "K", "omit_parameters": {"openai/m": ["temperature"]}}))
        assert settings["provider_config"]["omit_parameters"] == {"openai/m": ["temperature"]}

    def test_rejected_by_codex(self) -> None:
        with pytest.raises(ValueError, match="unsupported_provider_config_fields"):
            normalize_model_configuration(self._config("codex", {"omit_parameters": {"openai/m": ["temperature"]}}))


class TestHttpTransportRequest:
    SCHEMA = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "pattern": "^a+$"},
            "named": {"type": "object", "properties": {}, "maxProperties": 3},
        },
        "required": ["pattern"],
    }

    def _transport(self, monkeypatch: pytest.MonkeyPatch, model: str, omit: dict | None = None):
        from era.models.http_model_transport import HTTPModelTransport

        monkeypatch.setenv("ERA_TEST_KEY", "k")
        provider: dict = {"api_key_env": "ERA_TEST_KEY"}
        if omit:
            provider["omit_parameters"] = omit
        settings = normalize_model_configuration(
            {
                "model_backend": "openrouter",
                "provider_config": provider,
                "role_models": {"fa": {"model": model}},
                "context_tokens": 100000,
                "max_output_tokens": 4096,
            }
        )
        return HTTPModelTransport(settings)

    def _request(self, model: str) -> dict:
        return {
            "model": model,
            "messages": [{"role": "user", "content": "x"}],
            "max_tokens": 100,
            "temperature": 0.2,
            "response_format": {"type": "json_schema", "json_schema": {"name": "n", "strict": True, "schema": self.SCHEMA}},
        }

    def test_declared_parameter_is_not_sent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        transport = self._transport(monkeypatch, "openai/m", {"openai/m": ["temperature"]})
        body = transport._prepare(self._request("openai/m"), time.time() + 60, lambda: True)[0]
        assert "temperature" not in body

    def test_other_models_keep_the_parameter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        transport = self._transport(monkeypatch, "qwen/m", {"openai/m": ["temperature"]})
        body = transport._prepare(self._request("qwen/m"), time.time() + 60, lambda: True)[0]
        assert body["temperature"] == 0.2
        assert body["response_format"]["json_schema"]["schema"] == self.SCHEMA

    def test_openai_schema_is_adapted_without_touching_field_names(self, monkeypatch: pytest.MonkeyPatch) -> None:
        transport = self._transport(monkeypatch, "openai/m")
        request = self._request("openai/m")
        body = transport._prepare(request, time.time() + 60, lambda: True)[0]
        sent = body["response_format"]["json_schema"]["schema"]
        assert "pattern" in sent["properties"] and "pattern" not in sent["properties"]["pattern"]
        assert "maxProperties" not in sent["properties"]["named"]
        assert request["response_format"]["json_schema"]["schema"] == self.SCHEMA

    def test_strict_schema_helper_keeps_original(self) -> None:
        before = repr(self.SCHEMA)
        _openai_strict_schema(self.SCHEMA)
        assert repr(self.SCHEMA) == before
