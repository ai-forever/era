"""Project the currently permitted memory for one writer-side review."""

from __future__ import annotations

from collections import defaultdict

from ..core import fact_binding
from ..foundation.runtime_io import digest
from .fact_sources import collect
from . import fact_origins
from ..experience import fact_trust, weights
from .recall_advice import _RecallOwner


def visible_facts(network: _RecallOwner, key: str, task: dict, statement: str) -> list[dict]:
    """Use only the original borrow scope and revalidated citations. Exclude unrelated entries and raw owner data."""
    if not task.get("borrow_id") or not statement.strip() or task.get("report"):
        return []
    cards, _ = collect(network, key, task, task["borrow_id"], statement=statement, compare=True)
    visible = [card for card in cards if fact_binding.contains(card["claim"]["subject"], statement)]
    # Resolve each scope as a whole. Separate calls per card could label two
    # incompatible answers confirmed or overlook a shared source lineage.
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for card in visible:
        if card.get("comparison_only"):
            continue
        groups[fact_trust.scope(card["claim"])].append(card)
    confirmed: set[str] = set()
    for peers in groups.values():
        verdict = fact_trust.resolve(peers, owner_evidence=fact_origins.checked(peers))
        if verdict["state"] == "confirmed":
            confirmed.update(verdict["ids"])
    result: list[dict] = []
    for card in visible:
        c = card["claim"]
        result.append(
            dict(
                index=len(result),
                pin=digest([card["id"], card["version"], c]),
                **{k: c[k] for k in ("subject", "value", "period", "polarity", "relation", "statement")},
                status="confirmed" if card["id"] in confirmed else "attributed",
                same_source_is_not_independent=True,
                **({"comparison_only": True} if card.get("comparison_only") else {}),
            )
        )
    return result


def _entity(value: str) -> bool:
    # A date or isolated measurement is a poor bridge between unrelated facts.
    return len(value.strip()) >= 3 and any(c.isalpha() for c in value) and any(c.isupper() for c in value)


def research(network: _RecallOwner, key: str, task: dict, item: dict, peers: list[dict]) -> dict:
    """Let FA consider a single authorized hop. Indirect statements do not corroborate a proposal."""
    statement = item["result"]
    origins = fact_origins.for_statement(network, statement, item.get("evidence", ""))
    topic = (task.get("class_key") or task["envelope"].get("class_hint") or "").split(".")[0]
    author: dict = {"topic": topic}
    if topic:
        author["effective"] = weights.author_score(task["agent_id"], topic)
    links: list[dict] = []
    if task.get("borrow_id") and not task.get("report"):
        cards, _ = collect(network, key, task, task["borrow_id"], statement=statement)
        anchors = {fact_binding.norm(c[k]) for c in peers if not c.get("comparison_only") for k in ("subject", "value") if _entity(c[k])}
        for c in cards:
            claim = c["claim"]
            if fact_binding.contains(claim["subject"], statement):
                continue
            if any(_entity(claim[k]) and (fact_binding.norm(claim[k]) in anchors or fact_binding.contains(claim[k], statement)) for k in ("subject", "value")):
                links.append(dict(pin=digest([c["id"], c["version"], claim]), statement=claim["statement"], status="attributed"))
    return dict(origins=origins, related=links, author=author)
