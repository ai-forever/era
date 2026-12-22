"""Tokenize and rank memory candidates without model or storage access."""

from __future__ import annotations
import math
import re
import unicodedata
from collections import Counter


_WORD = re.compile(r"[^\W_]{2,}", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return _WORD.findall(unicodedata.normalize("NFC", text).casefold())


def bm25_rank(query: str, docs: list[tuple[str, str]], k1: float = 1.5, b: float = 0.75) -> list[tuple[str, float]]:
    """Rank (id, text) documents by decreasing BM25 score and return (id, score) pairs."""
    q = _tokens(query)
    if not q or not docs:
        return []
    toks = {i: _tokens(t) for i, t in docs}
    n = len(docs)
    avg = sum(len(t) for t in toks.values()) / n
    df: Counter = Counter()
    for t in toks.values():
        for w in set(t):
            df[w] += 1
    scores = {}
    for i, t in toks.items():
        tf = Counter(t)
        s = 0.0
        for w in q:
            if w not in tf:
                continue
            idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
            s += idf * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * len(t) / avg))
        if s > 0:
            scores[i] = s
    return sorted(scores.items(), key=lambda x: -x[1])
