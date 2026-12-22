"""Selection backends, their exceptions and the query-only journal backend."""

from __future__ import annotations

from typing import Protocol, TypeGuard


class QuerySelectionBackend(Protocol):
    """Selection interface implemented by a local catalogue or a service-model backend."""

    def select(
        self,
        *,
        question: str,
        intent: dict | None,
        facts: dict | None,
        capabilities: dict[str, bool | None] | list[str] | tuple[str, ...] | None,
        address: dict | None,
        budget: int | dict | None,
    ) -> dict:
        """Return the candidate materials and selection evidence for one query."""
        ...


class ExternalSelectionBackend(Protocol):
    """Select material using the external call context attached to an owner reservation."""

    def select(
        self,
        *,
        question: str,
        intent: dict | None,
        facts: dict | None,
        capabilities: dict[str, bool | None] | list[str] | tuple[str, ...] | None,
        address: dict | None,
        budget: int | dict | None,
        selection_context: dict,
    ) -> dict:
        """Return material for this reservation, using its original identity and deadline."""
        ...


def _performs_external_selection(backend: QuerySelectionBackend) -> TypeGuard[ExternalSelectionBackend]:
    return getattr(backend, "external_selection", False) is True


class QuerySelectionBlocked(ValueError):
    """Durable external operation receipt; replay never dispatches again."""

    def __init__(self, receipt: dict[str, object]) -> None:
        self.receipt = receipt
        state = receipt.get("state")
        if not isinstance(state, str):
            raise ValueError("invalid_selection_receipt_state")
        super().__init__("query_external_selection_" + state + "_no_retry")


class QuerySelectionPending(QuerySelectionBlocked):
    pass


class QuerySelectionFailed(QuerySelectionBlocked):
    pass


class QuerySelectionInvalid(QuerySelectionBlocked):
    """A completed external call failed current host or source validation."""


class JournalOnlyBackend:
    """Use explicitly for a query-only host; no core DB is opened or created."""

    def bind_namespace(self, namespace: str) -> None:
        """Accept a namespace without opening a memory backend."""
        return None
