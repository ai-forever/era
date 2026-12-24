"""Build, compare or roll back a derived address snapshot without writing to Era.

    python tools/reindex.py --source snapshot.json --index scratch.sqlite --limit 250
    python tools/reindex.py --source snapshot.json --index scratch.sqlite --activate
    python tools/reindex.py --source snapshot.json --index scratch.sqlite --rollback

The source is one authorized scope, not an unfiltered multi-tenant database.
Each card has an id, a positive integer version and an address (or beacon_json).
Optional queries contain goal, relation and constraints. The output compares
route resolution only. It never grants access or establishes applicability.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager, closing
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from era.core.situation_schema import DUAL_SCHEMA
from era.experience import address_search as search
from era.experience.beacon_addressing import resolve_address
from era.experience.beacon_values import label, labels
from era.foundation.runtime_io import canonical, digest

_APP = 0x45524135


def _address(row: dict) -> dict:
    if "beacon_json" in row:
        value = row["beacon_json"]
        address = (json.loads(value) if isinstance(value, str) else value)["address"]
        if "address" in row and row["address"] != address:
            raise ValueError("two_addresses_for_one_revision")
    else:
        address = row.get("address", row)
    goal, relation = address["goal"], address["relation"]
    if goal is None or relation is None:
        raise ValueError("missing_address")
    return dict(goal=label(goal), relation=label(relation), constraints=labels(address["constraints"]))


@dataclass(frozen=True)
class Snapshot:
    checksum: str
    cards: dict
    queries: list

    @classmethod
    def load(cls, path: Path) -> Snapshot:
        data = path.read_bytes()
        doc = json.loads(data)
        if not isinstance(doc, dict) or not isinstance(doc.get("cards"), list) or not isinstance(doc.get("queries", []), list):
            raise ValueError("expected_cards_and_optional_queries")
        cards = {}
        for row in doc["cards"]:
            aid, version = row["id"], row["version"]
            if not isinstance(aid, str) or not aid.strip() or aid in cards or type(version) is not int or version < 1:
                raise ValueError("one_active_version_per_card_required")
            cards[aid] = dict(address=_address(row), version=version, source=digest(row))
        return cls(hashlib.sha256(data).hexdigest(), cards, [_address(x) for x in doc.get("queries", [])])

    def verify(self, path: Path) -> None:
        if hashlib.sha256(path.read_bytes()).hexdigest() != self.checksum:
            raise ValueError("snapshot_changed_during_operation")


def _connect(path: Path, *, new: bool, readonly: bool = False) -> sqlite3.Connection:
    # No creation by an implicit sqlite connect and no migration of another DB.
    if new:
        path.touch(exist_ok=False)
    uri = path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw")
    db = sqlite3.connect(uri, uri=True, timeout=10)
    db.execute("PRAGMA trusted_schema = OFF")
    if not new and db.execute("PRAGMA application_id").fetchone()[0] != _APP:
        db.close()
        raise ValueError("different_index_format")
    return db


def _init(db: sqlite3.Connection, snap: Snapshot) -> None:
    db.execute("BEGIN IMMEDIATE")
    db.execute(f"PRAGMA application_id = {_APP}")
    db.execute("CREATE TABLE state(single INTEGER PRIMARY KEY CHECK(single=1), snapshot TEXT, schema TEXT, policy TEXT)")
    db.execute("INSERT INTO state VALUES(1,?,?,?)", (snap.checksum, search.VERSION, "legacy"))
    db.execute("CREATE TABLE projection(id TEXT PRIMARY KEY, version INTEGER, source TEXT, legacy TEXT, derived TEXT)")
    db.commit()


def _policy(db: sqlite3.Connection, snap: Snapshot) -> str:
    row = db.execute("SELECT snapshot,schema,policy FROM state WHERE single=1").fetchone()
    if not row or tuple(row[:2]) != (snap.checksum, search.VERSION) or row[2] not in ("legacy", "active"):
        raise ValueError("different_source_or_interpreter_use_new_index")
    return row[2]


def _projection(card: dict) -> tuple:
    addr = card["address"]
    return (card["version"], card["source"], digest(addr), canonical(search.derived(addr)))


def _cached(db: sqlite3.Connection, snap: Snapshot) -> dict[str, dict]:
    cached = {}
    for aid, *saved in db.execute("SELECT id,version,source,legacy,derived FROM projection ORDER BY id"):
        if aid not in snap.cards or tuple(saved) != _projection(snap.cards[aid]):
            raise ValueError("stale_or_corrupt_projection")
        cached[aid] = json.loads(saved[-1])
    return cached


def _pairs(snap: Snapshot, cached: dict) -> list[tuple[dict, dict]]:
    if len(cached) != len(snap.cards):
        raise ValueError("incomplete_address_index")
    return [(snap.cards[aid]["address"], key) for aid, key in cached.items()]


@contextmanager
def bind_index(source: Path, index: Path) -> Iterator[str]:
    """Bind the owner-approved mode and a checked key cache only for this context."""
    snap = Snapshot.load(source)
    with closing(_connect(index, new=False, readonly=True)) as db:
        db.execute("BEGIN")
        mode = _policy(db, snap)
        pairs = _pairs(snap, _cached(db, snap)) if mode == "active" else []
        snap.verify(source)
    with search.search_mode(mode), search.projection_cache(pairs):
        yield mode


def reindex(source: Path, index: Path, *, batch: int = 100, limit: int | None = None, action: str = "shadow") -> dict:
    """One bounded run. Every committed batch is independently resumable."""
    if type(batch) is not int or batch < 1 or (limit is not None and (type(limit) is not int or limit < 1)):
        raise ValueError("invalid_batch_or_limit")
    if action not in ("activate", "rollback", "shadow"):
        raise ValueError("invalid_index_action")
    if index.resolve() == source.resolve() or (index.exists() and index.samefile(source)):
        raise ValueError("source_cannot_be_index")
    snap = Snapshot.load(source)
    new = not index.exists()
    if new and action == "rollback":
        raise ValueError("no_index_to_roll_back")
    with closing(_connect(index, new=new)) as db:
        if new:
            _init(db, snap)
        prior = _policy(db, snap)
        if action == "rollback":
            # Never require a new key to be valid merely to turn it off.
            with db:
                db.execute("BEGIN IMMEDIATE")
                _policy(db, snap)
                snap.verify(source)
                db.execute("UPDATE state SET policy='legacy' WHERE single=1")
            return dict(action=action, source=snap.checksum, version=search.VERSION, prior=prior, policy="legacy")
        cached = _cached(db, snap)
        reused = len(cached)
        pending = sorted(snap.cards.keys() - cached.keys())[:limit]
        for offset in range(0, len(pending), batch):
            ids = pending[offset : offset + batch]
            rows = [(aid, *_projection(snap.cards[aid])) for aid in ids]
            with db:
                db.execute("BEGIN IMMEDIATE")
                _policy(db, snap)
                db.executemany("INSERT OR IGNORE INTO projection VALUES(?,?,?,?,?)", rows)
        with db:
            db.execute("BEGIN IMMEDIATE")
            prior = _policy(db, snap)
            cached = _cached(db, snap)
            complete = len(cached) == len(snap.cards)
            diffs: list[dict] = []
            if complete:
                with search.projection_cache(_pairs(snap, cached)), search.search_mode("shadow") as diffs:
                    for q in snap.queries:
                        resolve_address(dict(q, encoding_evidence={"schema": DUAL_SCHEMA}), snap.cards)
            snap.verify(source)
            if action == "activate":
                if not complete:
                    raise ValueError("incomplete_address_index")
                db.execute("UPDATE state SET policy='active' WHERE single=1")
            return dict(
                action=action,
                source=snap.checksum,
                version=search.VERSION,
                prior=prior,
                policy=_policy(db, snap),
                reused=reused,
                indexed=len(cached),
                total=len(snap.cards),
                complete=complete,
                comparisons=diffs,
                changed=sum(row["changed"] for row in diffs),
                existing_rows_unchanged=True,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--batch", type=int, default=100)
    parser.add_argument("--limit", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--activate", dest="action", action="store_const", const="activate")
    mode.add_argument("--rollback", dest="action", action="store_const", const="rollback")
    parser.set_defaults(action="shadow")
    args = parser.parse_args()
    print(json.dumps(reindex(**vars(args)), ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
