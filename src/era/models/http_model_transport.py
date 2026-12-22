"""HTTP transport for OpenRouter and OpenAI-compatible endpoints."""

from __future__ import annotations
from collections.abc import Callable
from collections.abc import Iterator

import asyncio
from contextlib import AsyncExitStack, contextmanager
from copy import deepcopy
from functools import partial
from hashlib import sha256
from http.cookiejar import CookieJar, DefaultCookiePolicy
import json
import threading
import time

import httpx

from ..foundation.failure_codes import provider_error_code

from .http_model_session import current_session, http_model_session
from .model_timings import StageTimings
from .model_environment import environment_value
from .model_proxy import resolve_proxy, validate_proxy_options
from .model_configuration import (
    OPENROUTER_BASE_URL,
    OPENROUTER_CHAT_URL,
    is_env_name,
    is_https_endpoint,
    omitted_request_parameters,
    openrouter_provider_routes,
)


from .http_model_session import _Session


from .transport_common import unique_object, ModelTransportError, _active, _json, _openai_strict_schema, _provider_name, _request, _response, _transport_limits


async def _error_code(response: httpx.Response) -> str | None:
    """Read at most 8 KiB of a failed reply and keep only its provider error code."""
    body = b""
    try:
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > 8192:
                break
        return provider_error_code(json.loads(body))
    except (ValueError, UnicodeError, httpx.HTTPError):
        return None


class HTTPModelTransport:
    """Use complete or await acomplete. A session reuses connections across calls."""

    @contextmanager
    def session(self) -> Iterator[HTTPModelTransport]:
        """Share the HTTP connection pool for the lifetime of the calling operation."""
        with http_model_session():
            yield self

    def __init__(self, config: dict) -> None:
        self.backend = config["model_backend"]
        self.options = dict(config.get("provider_config") or {})
        default = OPENROUTER_BASE_URL if self.backend == "openrouter" else ""
        base = self.options.get("base_url", default)
        if not isinstance(base, str) or not is_https_endpoint(base.rstrip("/")):
            raise ModelTransportError("model_https_endpoint_required", backend=self.backend)
        base = base.rstrip("/")
        self.url = base if base.endswith("/chat/completions") else base + "/chat/completions"
        if self.backend == "openrouter" and self.url != OPENROUTER_CHAT_URL:
            raise ModelTransportError("openrouter_endpoint_mismatch", backend=self.backend)
        self.key_env = self.options.get("api_key_env", "OPENROUTER_API_KEY" if self.backend == "openrouter" else "ERA_LLM_API_KEY")
        if not is_env_name(self.key_env):
            raise ModelTransportError("model_api_key_env_invalid", backend=self.backend)
        self.max_request_bytes, self.max_response_bytes, self.timeout = _transport_limits(self.options, config)
        try:
            validate_proxy_options(self.options)
            self.provider_routes = openrouter_provider_routes(self.options, self.backend)
            self.omitted_parameters = omitted_request_parameters(self.options)
        except ValueError as exc:
            raise ModelTransportError(str(exc), backend=self.backend) from None

    def _prepare(
        self,
        request: dict,
        deadline: float,
        is_active: Callable[[], bool],
    ) -> tuple[dict, str, float, str | None, str]:
        _active(deadline, is_active)
        request = _request(request, self.max_request_bytes)
        for name in self.omitted_parameters.get(request["model"], ()):
            request.pop(name, None)
        if self.backend == "openrouter" and request["model"].startswith("openai/") and isinstance(request.get("response_format"), dict):
            request["response_format"] = _openai_strict_schema(request["response_format"])
        try:
            proxy, proxy_mode = resolve_proxy(self.options)
        except ValueError as exc:
            raise ModelTransportError(str(exc), backend=self.backend, model=request["model"]) from None
        if self.backend == "openrouter":
            # One client request need not equal one physical provider attempt.
            request["provider"] = {"allow_fallbacks": False, "require_parameters": True, **deepcopy(self.provider_routes)}
            if "reasoning_effort" in request:
                request["reasoning"] = {"effort": request.pop("reasoning_effort")}
        if len(_json(request).encode("utf-8")) > self.max_request_bytes:
            raise ModelTransportError("model_request_too_large", backend=self.backend, model=request["model"])
        key = environment_value(self.key_env)
        if not key or any(c in key for c in "\r\n"):
            raise ModelTransportError("model_api_key_missing", backend=self.backend, model=request["model"])
        return request, key, min(deadline, time.time() + self.timeout), proxy, proxy_mode

    def complete(self, request: dict, *, deadline: float, is_active: Callable[[], bool]) -> dict:
        """Submit one HTTP completion and return its reply with transport evidence."""
        args = self._prepare(request, deadline, is_active)
        run = partial(self._complete, *args, is_active=is_active)
        pool = current_session()
        if pool is not None:
            return pool.submit(partial(run, pool=pool)).result()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            # Synchronous hosts may already be running an event loop. Never
            # nest asyncio.run or attach a pooled client to a foreign loop.
            with http_model_session() as pool:
                return pool.submit(partial(run, pool=pool)).result()
        return asyncio.run(run())

    async def acomplete(self, request: dict, *, deadline: float, is_active: Callable[[], bool]) -> dict:
        """Await an HTTP completion with the same cancellation and deadline checks as complete."""
        args = self._prepare(request, deadline, is_active)
        pool = current_session()
        if pool is None:
            return await self._complete(*args, is_active=is_active)
        cancelled = threading.Event()
        run = partial(self._complete, *args, pool=pool, is_active=lambda: not cancelled.is_set() and is_active())
        future = asyncio.wrap_future(pool.submit(run))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # Let the I/O loop close the stream before the owner can release
            # the operation and its clients. An interrupted send is never retried.
            cancelled.set()
            await asyncio.gather(future, return_exceptions=True)
            raise

    async def _complete(
        self,
        request: dict,
        key: str,
        effective: float,
        proxy: str | None,
        proxy_mode: str,
        *,
        is_active: Callable[[], bool],
        pool: _Session | None = None,
    ) -> dict:
        started = time.time()
        timings = StageTimings()
        timings.start("http_client")
        state = {"sent": False}

        async def call() -> dict:
            timeout = max(0.001, effective - time.time())

            def create_client() -> httpx.AsyncClient:
                # Provider cookies were never part of the one-shot protocol.
                cookies = CookieJar(policy=DefaultCookiePolicy(allowed_domains=()))
                return httpx.AsyncClient(follow_redirects=False, trust_env=False, proxy=proxy, timeout=timeout, cookies=cookies)

            async with AsyncExitStack() as stack:
                if pool is None:
                    client = await stack.enter_async_context(create_client())
                else:
                    identity = sha256(_json([self.backend, self.url, self.key_env, key, proxy, self.provider_routes]).encode()).digest()
                    client = await pool.client_for(identity, create_client)
                _active(effective, is_active)
                state["sent"] = True
                timings.start("http_headers")
                async with client.stream(
                    "POST",
                    self.url,
                    content=_json(request).encode("utf-8"),
                    timeout=max(0.001, effective - time.time()),
                    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                ) as response:
                    timings.start("http_body")
                    if response.status_code != 200:
                        evidence: dict[str, object] = {"http_status": response.status_code}
                        if code := await _error_code(response):
                            evidence["provider_code"] = code
                        raise ModelTransportError("model_http_status", backend=self.backend, model=request["model"], dispatch_started=True, evidence=evidence)
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        _active(effective, is_active)
                        size += len(chunk)
                        if size > self.max_response_bytes:
                            raise ModelTransportError("model_response_too_large", dispatch_started=True)
                        chunks.append(chunk)
                    timings.snapshot()
                    try:
                        raw = json.loads(b"".join(chunks), object_pairs_hook=unique_object)
                    except (ValueError, UnicodeError):
                        raise ModelTransportError("model_response_invalid_json", dispatch_started=True) from None
                    if not isinstance(raw, dict):
                        raise ModelTransportError("model_response_invalid_json", dispatch_started=True)
                    _active(effective, is_active)
                    reported_provider = _provider_name(raw.get("provider"))
                    allowed = self.provider_routes.get("only", [])
                    confirmed = bool(reported_provider and reported_provider.casefold() in {v.casefold() for v in allowed})
                    if allowed and not confirmed:
                        raise ModelTransportError(
                            "model_provider_unconfirmed", dispatch_started=True, evidence={"actual_provider": reported_provider, "usage": raw.get("usage")}
                        )
                    return _response(
                        raw,
                        backend=self.backend,
                        model=request["model"],
                        started=started,
                        metadata={
                            "client_requests": 1,
                            "proxy_mode": proxy_mode,
                            "stage_timings_s": timings.snapshot(),
                            "requested_provider_route": deepcopy(self.provider_routes),
                            "actual_provider": reported_provider,
                            "provider_identity_verified": confirmed,
                            "model_identity_verified": raw.get("model") == request["model"],
                        },
                    )

        task = asyncio.create_task(call())
        try:
            while not task.done():
                _active(effective, is_active)
                await asyncio.wait({task}, timeout=min(0.1, max(0.001, effective - time.time())))
            return await task
        except Exception as exc:
            # HTTPX receives exactly the remaining operation budget. OS timer
            # resolution can deliver its expiry before the next wall-clock tick.
            if isinstance(exc, httpx.TimeoutException):
                exc = ModelTransportError("model_deadline_exceeded")
            if isinstance(exc, ModelTransportError):
                raise ModelTransportError(
                    exc.code,
                    backend=self.backend,
                    model=request["model"],
                    dispatch_started=state["sent"],
                    evidence={
                        **exc.evidence,
                        "proxy_mode": proxy_mode,
                        "stage_timings_s": timings.snapshot(),
                        "requested_provider_route": deepcopy(self.provider_routes),
                    },
                ) from None
            raise ModelTransportError(
                "model_http_failed",
                backend=self.backend,
                model=request["model"],
                dispatch_started=state["sent"],
                evidence={"proxy_mode": proxy_mode, "stage_timings_s": timings.snapshot(), "requested_provider_route": deepcopy(self.provider_routes)},
            ) from None
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
