"""Interface used by an Era operation to dispatch one model turn."""

from collections.abc import Callable
from typing import Any, Protocol


class ModelTransport(Protocol):
    def complete(self, request: dict[str, Any], *, deadline: float, is_active: Callable[[], bool]) -> dict[str, Any]:
        """Return the completion and its dispatch evidence before the deadline.

        Check cancellation through is_active. A transport failure carries
        whether the external turn may already have started.
        """
        ...
