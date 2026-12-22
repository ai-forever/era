"""Exclusive checkout of a stdio server inside one explicitly configured owner operation."""

from collections.abc import Hashable
from collections.abc import Iterator
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
from threading import Condition
from typing import Generic, Protocol, TypeVar


_scope: ContextVar["CodexProcessSession | None"] = ContextVar("era_codex_model_session", default=None)


class _Closable(Protocol):
    def close(self) -> None:
        """Stop the retained server and release its process resources."""
        ...


_Server = TypeVar("_Server", bound=_Closable)


class CodexProcessSession(Generic[_Server]):
    def __init__(self) -> None:
        self.lock = Condition()
        self.idle: dict[Hashable, _Server] = {}
        self.in_use = 0
        self.closed = False

    def take(self, identity: Hashable) -> _Server | None:
        """Acquire a checkout and remove the matching idle server from the pool when present."""
        with self.lock:
            if self.closed:
                raise RuntimeError("codex_model_session_closed")
            self.in_use += 1
            return self.idle.pop(identity, None)

    def release(self) -> None:
        """Release one outstanding checkout and wake waiting owners."""
        with self.lock:
            self.in_use -= 1
            self.lock.notify_all()

    def put(self, identity: Hashable, server: _Server) -> bool:
        """Return a reusable server to its key, declining duplicate or closed-pool entries."""
        with self.lock:
            if self.closed or identity in self.idle:
                return False
            self.idle[identity] = server
            return True

    def close(self) -> None:
        """Close idle processes and wait for every outstanding checkout to be released."""
        with self.lock:
            self.closed = True
            idle, self.idle = self.idle, {}
        try:
            with ExitStack() as cleanup:
                for server in idle.values():
                    cleanup.callback(server.close)
        finally:
            # Even a failed child cleanup must not abandon checked-out work.
            with self.lock:
                self.lock.wait_for(lambda: self.in_use == 0)


def current_codex_session() -> CodexProcessSession | None:
    """Return the process pool bound to this execution context, if one is active."""
    return _scope.get()


@contextmanager
def codex_model_session() -> Iterator[CodexProcessSession]:
    """Own reusable Codex subprocesses until all checked-out operations end."""
    session: CodexProcessSession = CodexProcessSession()
    token = _scope.set(session)
    try:
        yield session
    finally:
        _scope.reset(token)
        session.close()
