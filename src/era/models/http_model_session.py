"""Operation-owned HTTP clients, shared by synchronous and asynchronous callers."""

from collections.abc import Iterator
import asyncio
from contextlib import AsyncExitStack, ExitStack, contextmanager
from contextvars import ContextVar
from threading import Lock

from anyio.from_thread import BlockingPortal, start_blocking_portal
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from typing import TypeVar
import httpx

_Result = TypeVar("_Result")


_current: ContextVar["_Session | None"] = ContextVar("era_http_model_session", default=None)


class _Session:
    def __init__(self) -> None:
        self.lock = Lock()
        self.portal: BlockingPortal | None = None
        self.closed = False
        self.resources = ExitStack()
        self.clients: dict[bytes, httpx.AsyncClient] = {}
        self.client_contexts = AsyncExitStack()
        self.client_lock = asyncio.Lock()
        self.active: set[asyncio.Task] = set()

    def submit(self, run: Callable[[], Awaitable[_Result]]) -> Future[_Result]:
        # A portal starts only at the first HTTP request. Every pooled client
        # is opened, used and closed on this one loop, even across caller threads.
        with self.lock:
            if self.closed:
                raise RuntimeError("model_http_session_closed")
            if self.portal is None:
                self.portal = self.resources.enter_context(start_blocking_portal(name="era-http-model"))
            return self.portal.start_task_soon(self._run, run)

    async def _run(self, run: Callable[[], Awaitable[_Result]]) -> _Result:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("model_http_task_missing")
        self.active.add(task)
        try:
            return await run()
        finally:
            self.active.discard(task)

    async def client_for(self, identity: bytes, create: Callable[[], httpx.AsyncClient]) -> httpx.AsyncClient:
        async with self.client_lock:
            if identity not in self.clients:
                self.clients[identity] = await self.client_contexts.enter_async_context(create())
            return self.clients[identity]

    async def _shutdown(self) -> None:
        tasks = list(self.active)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.clients.clear()
        await self.client_contexts.aclose()

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
        with self.resources:
            if self.portal is not None:
                self.portal.call(self._shutdown)


def current_session() -> _Session | None:
    """Return the HTTP session pool currently bound to this execution."""
    return _current.get()


@contextmanager
def http_model_session() -> Iterator[_Session]:
    """Reuse connections within one owner operation and join its I/O thread on exit."""
    session = _Session()
    token = _current.set(session)
    try:
        yield session
    finally:
        _current.reset(token)
        session.close()
