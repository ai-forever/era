"""Cross-page ordering with a deterministic FA and no dependency on inspection order."""

from __future__ import annotations

import random

import pytest

from era.hosts.direct_ranking import PAGE_SIZE, combine


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("size", [0, 1, 24, 25, 49, 97, 432])
def test_merge_preserves_global_order(seed, size):
    rng = random.Random(seed)
    cards = [{"id": i, "body": "z" * rng.randrange(1, 2048)} for i in range(size)]
    rng.shuffle(cards)
    calls = []

    def rank(batch):
        ids = {card["id"] for card in batch}
        assert len(ids) == len(batch) <= PAGE_SIZE
        calls.append(ids)
        return sorted(batch, key=lambda card: card["id"])

    groups = [rank(cards[i : i + PAGE_SIZE]) for i in range(0, size, PAGE_SIZE)]
    calls.clear()
    result = list(combine(groups, rank))
    assert [card["id"] for card in result] == list(range(size))
    if size <= PAGE_SIZE:
        assert not calls


def test_empty_selection_makes_progress():
    pages = [[{"id": 24 * i + j} for j in range(24)] for i in range(6)]
    assert not list(combine(pages, lambda batch: []))


def test_long_cards_and_partial_selection():
    groups = [[{"id": i, "body": "x" * 25000} for i in range(start, 32, 2)] for start in range(2)]

    def rank(batch):
        assert len(batch) == 2
        return sorted((card for card in batch if card["id"] not in (0, 3)), key=lambda card: card["id"])

    assert [c["id"] for c in combine(groups, rank)] == [i for i in range(32) if i not in (0, 3)]
