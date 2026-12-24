"""One physical beacon graph. Direct admission changes trust, never storage.

Only the journal receipt and provenance map are host-side. Actual text, validated
beacon, immutable versions and edges live in the regular learning schema. Use the
journal connection for both schemas so the receipt cannot outrun the graph.
"""

from __future__ import annotations

from typing import Callable, Iterator
from .memory_context import _MemoryOwner
import json
import time
from uuid import uuid4

from ..foundation import config
from ..foundation.autonomy_journal import canonical, digest
from ..experience import beacon
from ..experience.work_order import _ORDER

DRAFT = {"anarchy": "fa_unreviewed", "solo": "fa_selected"}
_APPROVED = (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON)


def _schema(owner: _MemoryOwner) -> str:
    return '"' + owner.service.journal.core_schema.replace('"', '""') + '"'


def _topic(label: str) -> str:
    return label.strip().partition(".")[0]


def _label(text: object, fallback: str) -> str:
    return " ".join(str(text or "").casefold().split())[:235].strip() or fallback


def _address(item: dict, category: str, prompt: str) -> dict:
    # A caller cannot inject arbitrary dependencies, predicates or a review status.
    scope = _ORDER.get()
    if scope and scope[1] == prompt:
        return beacon.validate_metadata(scope[0].proposal())
    goal = _label(item.get("goal") or item.get("topic") or item.get("body") or prompt, "experience")
    relation = _label(item.get("relation") or item.get("type"), "experience")
    limits = [_label(item[k], k) for k in ("when", "limits") if item.get(k)]
    return beacon.validate_metadata(
        dict(
            schema="beacon-v1",
            address=dict(goal=goal, relation=relation, constraints=limits),
            pre=[],
            post=[dict(id="outcome", fact="application.confirmed", op="eq", value=True)],
            dependencies=[],
            coverage=[goal],
        )
    )


def install(owner: _MemoryOwner) -> None:
    """Initialize persistent records for this adapter."""
    db = owner.service.db
    with owner.service.journal.transaction():
        db.execute("""CREATE TABLE IF NOT EXISTS beacon_origins(
            artifact TEXT PRIMARY KEY, family TEXT NOT NULL, parent TEXT,
            mode TEXT NOT NULL, relation TEXT NOT NULL, item_type TEXT NOT NULL,
            operation TEXT NOT NULL, source_hash TEXT NOT NULL, context TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS beacon_family ON beacon_origins(family)")
        # Earlier FA-only profiles used disjoint, mutable rows. Import the last
        # surviving revision once, never manufacture missing historical versions.
        legacy_table = db.execute("SELECT to_regclass('fa_items')").fetchone()
        if not legacy_table or not legacy_table[0]:
            return
        for mode in DRAFT:
            lane = digest([owner.config["namespace"], mode])
            rows = db.execute(
                "SELECT class_name,artifact,version,kind,content,author,updated,revoked FROM fa_items WHERE lane=? ORDER BY updated,artifact", (lane,)
            ).fetchall()
            for cls, aid, version, kind, body, actor, updated, revoked in rows:
                if db.execute("SELECT 1 FROM beacon_origins WHERE artifact=?", (aid,)).fetchone():
                    continue
                item = json.loads(body.splitlines()[0])
                append(owner, mode, cls, actor, "legacy-" + aid, "", item, "legacy", None, "legacy-" + aid, {}, legacy=(aid, version, body, updated, revoked))


def append(
    owner: _MemoryOwner,
    mode: str,
    category: str,
    actor: str,
    task: str,
    prompt: str,
    item: dict,
    relation: str,
    parent: dict | None,
    operation: str,
    payload: dict,
    *,
    done_criteria: str = "",
    legacy: tuple | None = None,
) -> dict:
    """Record a revision and its provenance in the shared graph."""
    db, core = owner.service.db, _schema(owner)
    aid = "art_" + uuid4().hex[:16]
    now, revoked = time.time(), False
    version = 1 if not parent else parent["version"] + 1
    family = parent["family"] if parent else aid
    previous = parent["id"] if parent else None
    address = _address(item, category, prompt)
    body = canonical(item)
    if parent:
        if relation == "copy":
            body = parent["body"]
        elif relation == "addition":
            body = parent["body"] + "\n" + body
        address = parent["beacon"]
    if legacy:
        aid, version, body, now, revoked = legacy
        family = aid
    item_type = str(item.get("type", "experience")) if not parent else parent["type"]
    kind = {"fact": "знание", "tool": "tool"}.get(item_type, "skill")
    # Keep any reviewed parent live. A proposal has no authority to replace
    # a validated card or inherit its status, weight, reviews or applications.
    draft_parent = parent and parent["origin_mode"] in DRAFT
    if draft_parent:
        changed = db.execute(
            f"UPDATE {core}.artifacts SET retired=1 WHERE id=? AND version=? AND retired=0 AND status IN (?,?)", (previous, version - 1, *DRAFT.values())
        )
        if changed.rowcount != 1:
            raise ValueError("stale_beacon_parent")
    hub = db.execute(
        f"SELECT id FROM {core}.artifacts WHERE class_key=? AND retired=0 AND status IN (?,?,?,?,?) ORDER BY created_at,id LIMIT 1",
        (category, *_APPROVED, *DRAFT.values()),
    ).fetchone()
    db.execute(
        f"""INSERT INTO {core}.artifacts
        (id,kind,class_key,env,title,body,preconditions,version,supersedes,author_id,status,
         created_at,retired,pre_json,source_task_id,origin,beacon_json)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            aid,
            kind,
            category,
            "общая",
            address["address"]["goal"],
            body,
            str(item.get("when", "")),
            version,
            previous if draft_parent else None,
            actor,
            "отозван" if revoked else DRAFT[mode],
            now,
            int(revoked),
            canonical(address["pre"]),
            None,
            mode,
            canonical(address),
        ),
    )
    # Direct tasks are host records with no synthetic core agent or practice score.
    source = dict(task=task, prompt=prompt, journal=payload.get("journal", ""), outcome=payload.get("outcome", ""), result=payload.get("result", ""), item=item)
    if done_criteria:
        source["done_criteria"] = done_criteria
    if payload.get("positive_experience") is not None:
        source["context_id"] = payload["positive_experience"]["context_id"]
    db.execute(
        "INSERT INTO beacon_origins VALUES (?,?,?,?,?,?,?,?,?)",
        (aid, family, previous, mode, relation, item_type, operation, digest(source), canonical(source)),
    )
    for ref, rel in ((hub[0] if hub else None, "same_class"), (previous, "supersedes" if draft_parent else "proposed_revision")):
        if ref and ref != aid:
            db.execute(f"INSERT INTO {core}.links(src,dst,rel) VALUES(?,?,?) ON CONFLICT DO NOTHING", (aid, ref, rel))
    return dict(id=aid, version=version, family=family, origin_mode=mode, parent=previous, status=DRAFT[mode])


def rows(owner: _MemoryOwner, category: str | None = None, *, include_history: bool = False) -> Iterator[dict]:
    """Read shared, scoped versions. Only the most recent direct revision competes.
    A valid Bastion version of the same family remains independently available.
    """
    db, core = owner.service.db, _schema(owner)
    scope = ""
    params: list[object] = []
    if category is not None and not _ORDER.get():
        scope, params = " AND a.class_key=?", [category]
    elif category is not None:
        scope = " AND split_part(a.class_key,'.',1)=?"
        params = [_topic(category)]
    current = ""
    if not include_history:
        now = time.time()
        current = """ AND a.retired=0 AND (a.valid_from IS NULL OR a.valid_from<=?)
          AND (a.valid_until IS NULL OR a.valid_until>?) AND a.status IN (?,?,?,?,?)"""
        params.extend([now, now, *_APPROVED, *DRAFT.values()])
    records = db.execute(
        f"""SELECT a.id,a.version,a.kind,a.class_key,a.author_id,a.status,a.origin,
            a.retired,a.created_at,a.beacon_json,a.body,b.mode,b.family,b.parent,b.relation,b.item_type,b.source_hash
        FROM {core}.artifacts a LEFT JOIN beacon_origins b ON a.id=b.artifact
        WHERE a.beacon_json!='{{}}' {scope} {current} ORDER BY a.created_at DESC,a.id""",
        tuple(params),
    ).fetchall()
    for rec in records:
        v = dict(rec)
        mode = v["mode"] or "bastion"
        if not include_history:
            if mode != "bastion" and DRAFT[mode] != v["status"]:
                continue
            if mode == "bastion":
                from ..experience import provenance

                if v["status"] not in _APPROVED or not provenance.is_usable(v["id"])["usable"]:
                    continue
        trail: list[dict] = []
        ancestor = v["parent"]
        valid = True
        while ancestor:
            prior = db.execute(
                f"""SELECT a.id,a.status,a.author_id,a.version,a.retired,a.valid_from,a.valid_until,
                   b.parent,b.mode,b.source_hash,b.relation FROM {core}.artifacts a
                   LEFT JOIN beacon_origins b ON a.id=b.artifact WHERE a.id=?""",
                (ancestor,),
            ).fetchone()
            if not prior or any(node["id"] == ancestor for node in trail):
                raise ValueError("broken_beacon_lineage")
            original = prior["mode"] or "bastion"
            if not include_history:
                if original == "bastion":
                    from ..experience import provenance

                    valid = bool(
                        not prior["retired"]
                        and prior["status"] in _APPROVED
                        and (prior["valid_from"] is None or prior["valid_from"] <= now)
                        and (prior["valid_until"] is None or prior["valid_until"] > now)
                        and provenance.is_usable(ancestor)["usable"]
                    )
                elif prior["status"] != DRAFT[original]:
                    valid = False
                if not valid:
                    break
            trail.append(
                dict(
                    id=ancestor,
                    version=prior["version"],
                    author=prior["author_id"],
                    origin_mode=original,
                    relation=prior["relation"] or "native",
                    source_hash=prior["source_hash"],
                )
            )
            ancestor = prior["parent"]
        if not valid:
            continue
        origins = sorted({mode, *(step["origin_mode"] for step in trail)})
        yield dict(
            lineage=trail,
            origins=origins,
            contains_unreviewed="anarchy" in origins,
            id=v["id"],
            version=v["version"],
            type=v["item_type"] or v["kind"],
            body=v["body"],
            family=v["family"] or v["id"],
            origin_mode=mode,
            author=v["author_id"],
            parent=v["parent"],
            relation=v["relation"] or "native",
            status=v["status"],
            beacon=json.loads(v["beacon_json"]),
            class_name=v["class_key"],
            retired=bool(v["retired"]),
            updated=v["created_at"],
            source_hash=v["source_hash"],
        )


def pending(owner: _MemoryOwner, category: str, prompt: str) -> list[dict]:
    """Bastion can discover candidates but cannot issue unreviewed content."""
    scope = _ORDER.get()
    address = beacon.validate_metadata(scope[0].proposal())["address"] if scope and scope[1] == prompt else None
    if not owner.service.db.execute("SELECT 1 FROM beacon_origins LIMIT 1").fetchone():
        return []
    result = []
    for row in rows(owner, category):
        if row["origin_mode"] not in DRAFT or (address and address != row["beacon"]["address"]):
            continue
        if owner.service.db.execute(
            f"SELECT 1 FROM {_schema(owner)}.links l JOIN {_schema(owner)}.artifacts a ON a.id=l.src "
            "WHERE l.dst=? AND l.rel='reviewed_from' AND a.retired=0 AND a.status IN (?,?,?)",
            (row["id"], *_APPROVED),
        ).fetchone():
            continue
        result.append({k: row[k] for k in ("id", "version", "origin_mode", "origins", "contains_unreviewed", "status", "source_hash")})
        if len(result) >= 64:
            break
    return result


def _source(owner: _MemoryOwner, artifact: str, expected: str, error: str) -> dict:
    row = owner.service.db.execute("SELECT context FROM beacon_origins WHERE artifact=?", (artifact,)).fetchone()
    if not row:
        raise ValueError(error)
    source = json.loads(row[0])
    if digest(source) != expected:
        raise ValueError(error)
    return source


def review_source(owner: _MemoryOwner, artifact: str, version: int) -> dict:
    """Privileged owner retrieval, never a worker delivery or a trust upgrade."""
    with owner._lock:
        if owner.memory_mode != "bastion" or owner._disposed:
            raise RuntimeError("bastion_owner_required")
        row = next((v for v in rows(owner) if (v["id"], v["version"]) == (artifact, version)), None)
        if not row or row["origin_mode"] not in DRAFT:
            raise ValueError("inactive_candidate")
        source = _source(owner, artifact, row["source_hash"], "candidate_source_changed")
        sources = []
        for step in reversed(row["lineage"]):
            if step["origin_mode"] == "bastion":
                continue
            ancestor = _source(owner, step["id"], step["source_hash"], "ancestor_source_changed")
            sources.append(ancestor)
        return dict(candidate=row, source=source, prior_sources=sources, requires="ordinary_bastion_report")


def reconsider(
    owner: _MemoryOwner, artifact: str, version: int, *, submit: Callable[..., dict], opened: dict, operation: str, journal: str, result: str
) -> dict:
    """Submit one original proposal under the new task's evidence and normal review.
    Uses the host's authenticated report callable, with no automatic votes. If a
    revision contains multiple items, approval covers only the submitted item.
    """
    with owner._lock:
        packet = review_source(owner, artifact, version)
        source = packet["source"]
        item = source["item"]
        if not (isinstance(journal, str) and journal.strip() and isinstance(result, str) and result.strip()):
            raise ValueError("fresh_observation_required")
        data: dict = dict(operation=operation, outcome="success", journal=journal, result=result)
        if item.get("type") == "experience" and "body" in item:
            data["experience_candidates"] = [item["body"]]
        else:
            data["positive_experience"] = dict(context_id=opened["experience_request"]["context_id"], items=[item])
        reply = submit("report", **data)
        core = _schema(owner)
        with owner.service.journal.transaction():
            for row in reply.get("admitted", []):
                # The authenticated task, exact version, and native decision must
                # all match. No client-supplied result can elevate a draft.
                saved = owner.service.db.execute(
                    f"SELECT body FROM {core}.artifacts WHERE id=? AND version=? AND source_task_id=? AND status IN (?,?,?) AND retired=0",
                    (row["id"], row["version"], opened["task_id"], *_APPROVED),
                ).fetchone()
                if not saved:
                    continue
                method = item.get("action") or item.get("body")
                if not method or method not in saved[0]:
                    continue
                relation = "reviewed_from" if len(packet["candidate"]["body"].splitlines()) == 1 else "reviewed_fragment"
                owner.service.db.execute(f"INSERT INTO {core}.links(src,dst,rel) VALUES(?,?,?) ON CONFLICT DO NOTHING", (row["id"], artifact, relation))
        return reply
