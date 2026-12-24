"""Keep a task bound to its original trusted WorkOrder across owner restarts."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ..foundation.autonomy_journal import digest
from .network_errors import RequestError

if TYPE_CHECKING:
    from .memory_context import _MemoryOwner


def current(text: str | None = None) -> str | None:
    """Include the invocation as well as the reusable contract. Plain tasks have no binding."""
    from ..experience.work_order import _ORDER

    bound = _ORDER.get()
    if bound is None:
        return None
    order, prompt = bound
    if text is not None and prompt != text:
        raise RequestError(409, "work_order_scope_changed")
    return digest([order.proposal(), prompt])


def check(owner: _MemoryOwner, key: str) -> None:
    """Use the immutable opening request, even before a slice or interview exists."""
    sid = owner._sid()
    opening = "opening:" + digest([owner.service.namespace, sid, key])
    row = owner.service.db.execute(
        "SELECT body,digest FROM events WHERE event_id=? AND session_id=? AND task_key=? AND kind='task_opening'",
        (opening, sid, key),
    ).fetchone()
    expected = None
    if row:
        body = json.loads(row[0])
        if digest(body) != row[1] or digest(body["request"]) != body["request_hash"]:
            raise RequestError(409, "task_opening_mismatch")
        expected = body["request"].get("work_order_sha256")
    if expected != current():
        raise RequestError(409, "work_order_scope_changed")
