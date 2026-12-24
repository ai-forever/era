"""Owner-only, directional sharing of read-only facts in one authenticated namespace.

Use in the owner dispatch context, never as request data. This does not alter
the class of any task or artifact. Signed observations, eligibility, origin,
conflicts, version pins and revocation are checked by the normal fact path.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from ..foundation.autonomy_journal import cleaned, digest
from .network_errors import RequestError

from .network_access import NetworkContext

_Pair = tuple[str, str, str]
_policy: ContextVar[_Pair | None] = ContextVar("era_fact_pair", default=None)
_reader: ContextVar[tuple[str, str, str, str] | None] = ContextVar("era_fact_reader", default=None)


@contextmanager
def share_facts(*, namespace: str, author_class: str, reader_class: str) -> Iterator[None]:
    """Bind exactly two classes on this owner thread. The default has no cross-class route."""
    for name in (namespace, author_class, reader_class):
        if not isinstance(name, str) or not name.strip() or name.strip() != name or len(name) > 120 or cleaned(name) != name:
            raise ValueError("invalid_fact_pair")
    if author_class == reader_class:
        raise ValueError("distinct_fact_classes_required")
    token = _policy.set((namespace, author_class, reader_class))
    try:
        yield
    finally:
        _policy.reset(token)


@contextmanager
def dispatch_scope(network: NetworkContext, fingerprint: str, request: dict) -> Iterator[None]:
    """Bind an authorized sharing pair for the duration of one network request."""
    pair = _policy.get()
    if (
        not pair
        or not isinstance(request, dict)
        or request.get("namespace") != pair[0]
        or request.get("action") not in ("open", "query", "retry_encoding", "answer_clarification", "clarify_address", "report")
    ):
        yield
        return
    from .network_access import _label, authorize

    namespace, author, reader = pair
    principal = authorize(network.grants_path, fingerprint, namespace, "read")
    key = "net-" + digest([[namespace, *principal], _label(request.get("session")), _label(request.get("task"))])
    if request["action"] == "open":
        hint = request.get("class_hint")
    else:
        task = network.owner.service.session_task(network.sid, key)
        hint = task["envelope"].get("class_hint")
    if not isinstance(hint, str) or not hint.strip() or cleaned(hint) != hint:
        raise RequestError(403, "explicit_class_required")
    required = ("publish", "shared_facts_author") if hint.strip() == author else ("shared_facts",) if hint.strip() == reader else ()

    def check() -> None:
        for permission in ("read", *required):
            if authorize(network.grants_path, fingerprint, namespace, permission) != principal:
                raise RequestError(403, "access_denied")

    check()
    token = _reader.set((*pair, key) if hint.strip() == reader and request["action"] in ("query", "answer_clarification") else None)
    try:
        yield
        check()
    finally:
        _reader.reset(token)


def permitted_donor(namespace: str, key: str, current_class: str) -> str | None:
    """Check whether the current reader may use the proposed donor class."""
    binding = _reader.get()
    if binding and _policy.get() == binding[:3] and (namespace, current_class, key) == (binding[0], binding[2], binding[3]):
        return binding[1]
    return None
