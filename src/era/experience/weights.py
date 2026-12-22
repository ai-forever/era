"""Combine topic-specific author reputation, practice or knowledge validity, and graph structure with a configurable floor. Structural scores use personalized PageRank on the memory graph."""

from __future__ import annotations
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from ..storage.pg import Row

import json
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from ..storage.weight_records import WeightRecords

from ..storage import database as db


# Topic-specific author reputation with decay and bounded contributions.

REP_DECAY_DAYS = 120  # Reputation cools during inactivity at the configured decay rate.
_READ_TIME: ContextVar[float | None] = ContextVar("era_memory_read_time", default=None)


@contextmanager
def at_time(epoch: float) -> Iterator[None]:
    """Pin a collective read window without changing memory or operation time."""
    if type(epoch) not in (int, float) or not math.isfinite(epoch) or epoch <= 0:
        raise ValueError("invalid_memory_read_time")
    metadata = db.weight_records().snapshot_settings()
    if metadata.get("snapshot_frozen") == "1" and epoch != float(metadata.get("snapshot_effective_time", "nan")):
        raise ValueError("frozen_memory_read_time_mismatch")
    token = _READ_TIME.set(epoch)
    try:
        yield
    finally:
        _READ_TIME.reset(token)


def effective_time(now: float | None = None) -> float:
    """Pinned snapshot time controls decay; operation clocks remain wall time."""
    if now is not None:
        return now
    override = _READ_TIME.get()
    if override is not None:
        return override
    row = db.weight_records().frozen_time()
    if row:
        value = float(row[0])
        if not math.isfinite(value) or value <= 0:
            raise ValueError("invalid_snapshot_effective_time")
        return value
    return db.now()


def practice_reputation_key(artifact: dict) -> tuple:
    """Collapse siblings only when a durable multi-report proves provenance.

    Artifact utility remains independent. A single consuming attempt cannot
    award five author reputation events for five lessons from one source run.
    Legacy artifacts retain their existing per-artifact feedback semantics.
    """
    task = artifact.get("source_task_id")
    if task:
        row = db.weight_records().source_report(task)
        if row:
            payload, data = json.loads(row["payload"]), json.loads(row["data"])
            if isinstance(payload.get("new_experiences"), list) and any(item.get("artifact_id") == artifact["id"] for item in data.get("candidates", [])):
                return ("report", task, artifact["author_id"], topic_of(artifact))
    return ("artifact", artifact["id"], artifact["author_id"], topic_of(artifact))


def update_practice_reputation(artifact: dict, delta: float, credited: set[tuple]) -> None:
    """Apply one reputation change per proven source group in this attempt."""
    group = practice_reputation_key(artifact)
    if group not in credited:
        rep_update(artifact["author_id"], topic_of(artifact), delta)
        credited.add(group)


def rep_get(author_id: str, topic: str, *, now: float | None = None) -> float:
    """Return reputation after exponential decay since the last event."""
    r = db.weight_records().reputation(author_id, topic)
    if not r:
        return 0.0
    if not r["last_at"]:
        return r["score"]
    idle_days = max(0.0, (effective_time(now) - r["last_at"]) / 86400.0)
    return r["score"] * math.exp(-idle_days / REP_DECAY_DAYS)


def rep_update(author_id: str, topic: str, delta: float) -> None:
    """Update reputation under the writer lock, capped to the interval from zero to one, and record the time."""
    with db.atomic():
        now = time.time()
        cur = rep_get(author_id, topic, now=now)
        new = max(0.0, min(1.0, cur + delta))
        db.weight_records().update_reputation(author_id, topic, new, now)


# Practice weight and time-dependent knowledge validity.


def w_practice(n_ok: int, n_fail: int, *, setting: Callable[[str], float] | None = None) -> float:
    """Laplace prior with a configurable penalty for independently confirmed failure."""
    from . import settings

    penalty = (setting or settings.get)("PRACTICE_FAILURE_WEIGHT") if n_fail else 1
    return (n_ok + 1) / (n_ok + n_fail * penalty + 2)


# Historical promotion and author-feedback limits. Card utility counts distinct
# borrowers separately and gives one vote per borrower.
PRACTICE_CAP_PER_AGENT = 2


def w_practice_capped(artifact_id: str) -> tuple[float, int, int]:
    """Return the practice weight and effective verified successes and failures. Repeated applications by one agent count once; mixed results use the failure. Addressed negative claims also need independent verification."""
    from . import practice, policy
    from .beacon import has_beacon

    artifact = db.weight_records().artifact_address(artifact_id)
    if policy.current()["default_protocol"] == practice.PROTOCOL or practice.has_reports(artifact_id) or artifact and has_beacon(artifact):
        stats = practice.statistics(artifact_id)
        return w_practice(stats["n_ok"], stats["n_fail"]), stats["n_ok"], stats["n_fail"]
    ok, fail = db.practice_records().borrower_counts([artifact_id], addressed=False).get(artifact_id, (0, 0))
    return w_practice(ok, fail), ok, fail


def w_actuality(valid_from: float | None, valid_until: float | None, now: float | None = None) -> float:
    """Score knowledge by time: zero before its validity window, one inside it, then exponential decay."""
    from . import settings

    now = effective_time(now)
    if valid_from and now < valid_from:
        return 0.0
    if not valid_until or now <= valid_until:
        return 1.0
    overdue_days = (now - valid_until) / 86400.0
    return math.exp(-overdue_days / settings.get("KNOWLEDGE_DECAY_DAYS"))


# Personalized PageRank structural weights.


def ppr(personalize: list[str] | None = None) -> dict[str, float]:
    """The same PPR implementation/dangling policy as addressed retrieval."""
    from . import beacon_slice

    nodes, links = db.weight_records().graph()
    excluded = {"supersedes", "conflicts", "incompatible", "unresolved_conflict"}
    edges = [(row["src"], row["dst"]) for row in links if row["rel"] not in excluded]
    return beacon_slice.personalized_graph(nodes, edges, personalize or nodes)


# Recompute and read aggregate weights.


def topic_of(artifact: dict | Row) -> str:
    """Return the first class-key component used for author reputation."""
    return artifact["class_key"].split(".")[0]


def author_score(author_id: str, topic: str, *, now: float | None = None) -> float:
    """Read the author’s topic score under the configured practice protocol."""
    from . import practice, policy

    if policy.current()["default_protocol"] == practice.PROTOCOL:
        return practice.author_score(author_id, topic)
    return rep_get(author_id, topic, now=now)


def recompute_for(artifact_ids: Iterable[str] | None) -> None:
    """Update weights for affected artifacts, using stored structural scores until the next full recomputation."""
    ids = [i for i in dict.fromkeys(artifact_ids or []) if i]
    if not ids:
        return
    with db.atomic():
        _recompute(db.weight_records(), ids=ids)


def recompute_all(personalize: list[str] | None = None, *, now: float | None = None) -> None:
    """Recompute all three weight components for live artifacts. An optional fixed time supports reproducible checkpoints without adding reputation events or changing graph membership."""
    if now is not None and (type(now) not in (int, float) or not math.isfinite(now) or now <= 0):
        raise ValueError("recompute timestamp must be finite and positive")
    with db.atomic():
        _recompute(db.weight_records(), structural=ppr(personalize), now=now)


def _recompute(store: WeightRecords, *, ids: list[str] | None = None, structural: dict[str, float] | None = None, now: float | None = None) -> None:
    """Recalculate the chosen artifacts against their committed score inputs."""
    for artifact in store.active_inputs(ids):
        aid = artifact["id"]
        author = author_score(artifact["author_id"], topic_of(artifact), now=now)
        ok, failed = artifact["old_ok"], artifact["old_fail"]
        if artifact["kind"] == "знание":
            utility = w_actuality(artifact["valid_from"], artifact["valid_until"], now=now)
        else:
            utility, ok, failed = w_practice_capped(aid)
        graph = artifact["old_struct"] if structural is None else structural.get(aid, 0.0)
        store.save_components(aid, author, utility, graph, ok, failed, replace_structure=structural is not None)


def _current_components(artifact_id: str) -> dict | None:
    row = db.weight_records().components(artifact_id)
    if not row:
        return None
    result = dict(row)
    kind = result.pop("kind")
    if kind != "знание" and result["n_fail"]:
        # Older profiles may store the utility from a different penalty setting.
        # Only independently scored failures can change the current utility.
        result["w_utility"], result["n_ok"], result["n_fail"] = w_practice_capped(artifact_id)
    return result


def _total(w: dict | None, setting: Callable[[str], float] | None = None) -> float:
    from . import settings

    setting = setting or settings.get
    floor = setting("W_FLOOR")
    if not w:
        return floor
    val = setting("W_AUTHOR") * w["w_author"] + setting("W_UTILITY") * w["w_utility"] + setting("W_STRUCT") * w["w_struct"]
    return max(floor, val)


def total_weight(artifact_id: str) -> float:
    """Compute the combined weight from the current stored components."""
    return _total(_current_components(artifact_id))


def fact_signals(candidates: list[dict]) -> dict[str, dict]:
    """Audit the stored rank contribution against the exact W_AUTHOR=0 control.

    Called on already authorized materials. Keep the floor, utility and graph
    settings fixed. No reputation is inferred from an external prior or votes.
    """
    from . import settings

    if not candidates:
        return {}
    active = {key: settings.get(key) for key in ("W_AUTHOR", "W_UTILITY", "W_STRUCT", "W_FLOOR")}
    control = {**active, "W_AUTHOR": 0.0}
    signals = {}
    for card in candidates:
        aid = card["id"]
        row = _current_components(aid)
        total, without = _total(row, active.__getitem__), _total(row, control.__getitem__)
        signals[aid] = {
            "w_author": row["w_author"] if row else None,
            "author_coefficient": active["W_AUTHOR"],
            "total": total,
            "without_author": without,
            "author_delta": total - without,
        }
    return signals


def record_application(artifact_id: str, ok: bool) -> None:
    """Increment the artifact’s success or failure count for one recorded application."""
    with db.atomic():
        db.weight_records().record_application(artifact_id, ok)


def link(src: str, dst: str, rel: str) -> None:
    """Record a relation between two distinct artifacts."""
    if src == dst:
        return
    db.commit_independent_write("insert_link", (src, dst, rel))


def _view(w: dict | None, total: float) -> dict:
    if not w:
        return {"w_author": 0, "w_utility": 0, "w_struct": 0, "n_ok": 0, "n_fail": 0, "total": total}
    view = {**w, "total": round(total, 4)}
    view.pop("artifact_id", None)
    return view


def weights_view(artifact_id: str) -> dict:
    """Return the current component weights and their combined value."""
    w = _current_components(artifact_id)
    return _view(w, _total(w))


def _slice_components(store: WeightRecords, ids: list[str], setting: Callable[[str], float], current_protocol: Callable[[], str]) -> dict[str, dict]:
    from . import practice

    components, stale, addressed = {}, set(), set()
    for record in store.component_batch(ids):
        w = dict(record)
        kind, beacon = w.pop("kind"), w.pop("beacon_json")
        aid = w["artifact_id"]
        components[aid] = w
        if kind != "знание" and w["n_fail"]:
            stale.add(aid)
            if beacon not in ("", "{}"):
                addressed.add(aid)
    if stale:
        if current_protocol() == practice.PROTOCOL:
            addressed = stale
        else:
            addressed.update(store.addressed_artifacts(ids))
            addressed.intersection_update(stale)
        practice_rows = db.practice_records()
        counts = practice_rows.borrower_counts(sorted(addressed), addressed=True)
        counts.update(practice_rows.borrower_counts(sorted(stale - addressed), addressed=False))
        for aid in stale:
            ok, failed = counts.get(aid, (0, 0))
            components[aid].update(w_utility=w_practice(ok, failed, setting=setting), n_ok=ok, n_fail=failed)
    return components


def apply_slice_weights(rows: list[dict], agent_id: str) -> None:
    """Rank and explain all candidates from a single read snapshot."""
    from functools import cache
    from . import policy, settings

    if not rows:
        return
    with db.weight_records().snapshot() as store:
        personal = {}
        if agent_id:
            seeds = store.successful_seeds(agent_id)
            if seeds:
                personal = ppr(personalize=seeds)
        setting = cache(settings.get)
        current_protocol = cache(lambda: policy.current()["default_protocol"])
        for offset in range(0, len(rows), 256):
            batch = rows[offset : offset + 256]
            components = _slice_components(store, [row["id"] for row in batch], setting, current_protocol)
            for row in batch:
                aid = row["id"]
                w = components.get(aid)
                total = _total(w, setting)
                row["weight"] = total + setting("W_STRUCT") * personal.get(aid, 0.0) if personal else total
                row["weights"] = _view(w, total)
