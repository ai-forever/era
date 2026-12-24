"""Host interfaces shared by the memory adapters."""

from __future__ import annotations
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol, TYPE_CHECKING
from .experience_dialogue import _IntakeOwner

if TYPE_CHECKING:
    from ..storage.pg import PgConnection, Row


class _MemoryOwner(_IntakeOwner, Protocol):
    @property
    def memory_mode(self) -> str: ...
    @property
    def _disposed(self) -> bool: ...
    @property
    def _lock(self) -> AbstractContextManager: ...
    @property
    def host_key_path(self) -> Path: ...
    def _work(self, task_key: str) -> AbstractContextManager[str]: ...
    def _deliver(self, key: str, payload: dict) -> dict: ...
    def interrupt_task(self, task_key: str, reason: str) -> dict: ...


class _InterviewBackend(Protocol):
    db: PgConnection
    lane: str
    owner: _MemoryOwner

    def _task(self, key: str) -> Row: ...
