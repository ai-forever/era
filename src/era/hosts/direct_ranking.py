"""Merge page-local FA selections before spending the reader's budget."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator

from ..foundation.autonomy_journal import canonical

PAGE_SIZE = 24
PAGE_CHARS = 48_000
Rank = Callable[[list[dict]], list[dict]]


def _window(queue: deque[dict]) -> list[dict]:
    # Reserve room for both runs. A single large card is indivisible, as on first pass.
    batch: list[dict] = []
    remaining = PAGE_CHARS // 2
    while queue and len(batch) < PAGE_SIZE // 2:
        remaining -= len(canonical(queue[0]))
        if batch and remaining < 0:
            break
        batch.append(queue.popleft())
    return batch


def _merge(left: list[dict], right: list[dict], rank: Rank) -> Iterator[dict]:
    """Ask the same FA to interleave two ranked lists. Only its selected IDs survive."""
    queues = (deque(left), deque(right))
    while all(queues):
        batches = [_window(q) for q in queues]
        side = {c["id"]: i for i, batch in enumerate(batches) for c in batch}
        ordered = rank(batches[0] + batches[1])
        # Once a window is exhausted its unseen tail may outrank the other window.
        # Compare that tail before emitting the remaining cards. At least one window
        # advances even if the FA declines every candidate in one or both batches.
        stop = len(ordered)
        for i, queue in enumerate(queues):
            if queue:
                last = max((j for j, card in enumerate(ordered, 1) if side[card["id"]] == i), default=0)
                stop = min(stop, last)
        yield from ordered[:stop]
        for card in reversed(ordered[stop:]):
            queues[side[card["id"]]].appendleft(card)
    yield from queues[0]
    yield from queues[1]


def combine(pages: list[list[dict]], rank: Rank) -> Iterator[dict]:
    """Merge ranked, nonempty pages in balanced pairs. Never ask again for a single page."""
    while len(pages) > 2:
        merged = [list(_merge(pages[i], pages[i + 1], rank)) for i in range(0, len(pages) - 1, 2)]
        if len(pages) % 2:
            merged.append(pages[-1])
        pages = [page for page in merged if page]
    if len(pages) == 2:
        yield from _merge(pages[0], pages[1], rank)
    elif pages:
        yield from pages[0]
