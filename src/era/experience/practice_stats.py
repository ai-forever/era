"""Borrower counts, outcome zones and author scores derived from verified applications."""

from __future__ import annotations
from collections.abc import Iterable

from collections import Counter

from ..storage import database as db


def _refresh(ids: Iterable[str]) -> None:
    from . import weights

    for aid in set(ids):
        update_outcome_zone(aid)
    if ids:
        weights.recompute_for(list(set(ids)))


def has_reports(artifact_id: str) -> bool:
    """Return whether the artifact has at least one stored application report."""
    return bool(db.practice_records().has_artifact_reports(artifact_id))


def statistics(artifact_id: str) -> dict[str, int]:
    """Count distinct borrowers with scored local successes and failures for the artifact."""
    ok, failed = db.practice_records().borrower_counts([artifact_id], addressed=True).get(artifact_id, (0, 0))
    return {"n_ok": ok, "n_fail": failed, "count": ok + failed}


def update_outcome_zone(artifact_id: str) -> None:
    """Refresh the stored outcome label from scored borrower results."""
    s = statistics(artifact_id)
    zone = "неизвестно" if not s["count"] else ("успех" if s["n_ok"] >= s["n_fail"] else "неудача")
    db.practice_records().set_outcome(zone, artifact_id)


def author_score(author_id: str, topic: str) -> float:
    """Same capped practical prior as practical-v1, with addressed evidence only."""
    from . import weights

    store = db.practice_records()
    rows = store.scored_author_reports(author_id)
    dedup = {}
    for row in rows:
        if row["agent_id"] == author_id or weights.topic_of(dict(row)) != topic:
            continue
        key = (row["borrow_id"], row["agent_id"])
        if key not in dedup or row["result"] == "failure":
            dedup[key] = row["result"]
    counts = Counter((agent, result) for (_, agent), result in dedup.items())
    ok = sum(min(n, 2) for (_, result), n in counts.items() if result == "success")
    fail = sum(min(n, 2) for (_, result), n in counts.items() if result == "failure")
    return (1 + ok) / (2 + ok + 2 * fail)
