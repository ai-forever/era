"""Standalone model transports. No financial gateway and no automatic retry.

Codex uses normal authentication in a dedicated home or explicit existing login.
Era owns the JSON decision loop; Codex is not given tools or the worker session.
Missing usage or price remains unknown, independently of a successful response.
"""

from __future__ import annotations

from .model_protocol import ModelTransport
from .model_configuration import openrouter_provider_routes

# Imported names are re-exported: they are this module's public surface.
from .codex_model_transport import CodexModelTransport
from .http_model_transport import HTTPModelTransport
from .transport_common import ModelTransportError


def create_transport(config: dict) -> ModelTransport:
    """Instantiate the configured backend or the registered transport extension."""
    if not isinstance(config, dict):
        raise ModelTransportError("model_configuration_required")
    backend = config.get("model_backend")
    if not isinstance(backend, str):
        raise ModelTransportError("model_backend_required")
    from .model_registry import registered_provider

    extension = registered_provider(backend)
    if extension is not None:
        from .model_configuration import normalize_model_configuration

        settings = normalize_model_configuration(config, allow_incomplete=True)
        return extension.factory({**config, **settings})
    try:
        openrouter_provider_routes(config.get("provider_config") or {}, backend)
    except ValueError as exc:
        raise ModelTransportError(str(exc), backend=backend) from None
    if backend in {"openrouter", "openai-compatible"}:
        return HTTPModelTransport(config)
    if backend == "codex":
        return CodexModelTransport(config)
    raise ModelTransportError("model_backend_required")
