"""Private fact backlog derived from the latest, durable FA reviews. Never a source of proof."""

from __future__ import annotations

import json
from threading import RLock
from typing import Iterator, Protocol

from ..foundation.runtime_io import digest
from ..storage.pg import PgConnection


class _SessionLock(Protocol):
    @property
    def _lock(self) -> RLock: ...


class _ReviewOwner(Protocol):
    @property
    def owner(self) -> _SessionLock: ...

    @property
    def db(self) -> PgConnection: ...

    @property
    def sid(self) -> str: ...

    def _expired(self, key: str) -> bool: ...

    def _recheck_fact(self, key: str, event: dict, statement: str, quote: str) -> dict: ...


def _latest(network: _ReviewOwner) -> Iterator[tuple[str, dict, str]]:
    # Keep withdrawals and superseding reviews in the window BEFORE filtering by state.
    # A worker can neither add a backlog row through a separate endpoint nor restore an older one.
    rows = network.db.execute(
        """SELECT e.task_key,e.body,e.digest,t.state FROM events e
           JOIN (SELECT task_key, MAX(seq) AS last_seq FROM events WHERE session_id=? AND kind='experience_review'
                 GROUP BY task_key) f ON e.task_key=f.task_key AND e.seq=f.last_seq
           JOIN tasks t ON e.session_id=t.session_id AND e.task_key=t.task_key
           WHERE e.session_id=? AND e.kind='experience_review' ORDER BY e.seq""",
        (network.sid, network.sid),
    ).fetchall()
    for key, raw, expected, state in rows:
        event = json.loads(raw)
        if expected != digest(event):
            raise ValueError("experience_history_mismatch")
        if event.get("fact_owner"):
            yield key, event, state


def dependencies(network: _ReviewOwner) -> set[tuple[str, str]]:
    """Read dependencies once per authorized batch, never once for every candidate."""
    return {(event["fact_owner"]["task_id"], claim) for _, event, _ in _latest(network) for claim in event["fact_owner"]["dependent"]}


def states(review: dict) -> list[dict]:
    """Expose only the contributor's own unresolved item numbers and classifications."""
    result = []
    for c in review.get("fact_checks", []):
        status = c.get("confidence")
        if status not in ("disputed", "rejected", "pending"):
            status = "disputed" if c["relation"] == "conflicts" else "pending"
        result.append(dict(item=c["item"], state=status))
    return result


def entries(network: _ReviewOwner) -> list[dict]:
    """Inspect private non-published items without returning journal excerpts or author identities."""
    result = []
    for key, event, state in _latest(network):
        review = event["review"]
        if "final_decisions" in review or review["state"] not in ("clarification_required", "rejected"):
            continue
        for row in states(review):
            item = event["draft"]["positive_experience"]["items"][row["item"]]
            result.append(
                dict(
                    row,
                    pin=digest([key, review["review_sha256"], row["item"]]),
                    claim_sha256=digest(item.get("result", "")),
                    topic=event["fact_owner"]["topic"],
                    context_active=state in ("running", "recovery_required") and not network._expired(key),
                )
            )
    return result


def recheck(network: _ReviewOwner, statement: str, quote: str) -> list[dict]:
    """Re-enter the original interview only on an authorized, still-live, exact proposal.

    A finished task is immutable. It can supply a prior pending signal to a future
    submission but it can never acquire an unsolicited publication.
    """
    output: list[dict] = []
    with network.owner._lock:
        for key, event, state in _latest(network):
            review = event["review"]
            if review["state"] != "clarification_required":
                continue
            draft = event["draft"]
            items = draft["positive_experience"]["items"]
            matching = [
                r
                for r in states(review)
                if r["state"] != "rejected" and (items[r["item"]].get("result"), items[r["item"]].get("evidence")) == (statement, quote)
            ]
            if not matching:
                continue
            if state not in ("running", "recovery_required") or network._expired(key):
                output.append(dict(state="resubmission_required", admitted=[]))
            elif len(items) != 1 or not event["fact_owner"].get("grant") or draft["outcome"] != "success":
                output.append(dict(state="author_required", admitted=[]))
            else:
                output.append(network._recheck_fact(key, event, statement, quote))
    return output
