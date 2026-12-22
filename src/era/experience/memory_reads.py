"""Memory selection, relevance scores and applicability checks."""

from __future__ import annotations
from era.core.ranking import (
    _WORD as _WORD,
    _tokens as _tokens,
    bm25_rank as bm25_rank,
)
from era.core.experience_checks import (
    _valid_pre as _valid_pre,
    check_pre as check_pre,
)
from collections.abc import Callable
from collections.abc import Iterator

import json
from contextlib import contextmanager
from contextvars import ContextVar

from era.foundation import config
from era.storage import database as db
from era.models import llm
from era.experience import weights


_SITUATION: ContextVar[dict | None] = ContextVar("era_beacon_situation", default=None)


@contextmanager
def situation_scope(situation: dict) -> Iterator[None]:
    """Keep assembly, borrowing and write typing on the same strict contract."""
    from era.experience import beacon

    token = _SITUATION.set(beacon.normalize_situation(situation))
    try:
        yield
    finally:
        _SITUATION.reset(token)


def current_situation() -> dict | None:
    """Return a detached copy of the active operation's situation, or None outside a scope."""
    value = _SITUATION.get()
    return json.loads(json.dumps(value)) if value is not None else None


# BM25 fallback retrieval.


def existing_experience(raw: str, class_key: str, env: str, *, typed_beacon: dict | None = None) -> str | None:
    """Find a duplicate at the same address, preserving significant inner whitespace.

    This does not infer semantic equivalence. The context judge handles
    novelty; repeated worker text needs neither a new panel nor publication.
    """
    key = raw.replace("\r\n", "\n").strip("\n")
    strict = current_situation()
    for row in db.memory_rows().live_experience(class_key, env):
        if row["body"].replace("\r\n", "\n").strip("\n") == key:
            from . import provenance

            if row["status"] not in READABLE or not provenance.within_window(dict(row), weights.effective_time()):
                continue
            if strict is not None:
                from era.experience import beacon

                metadata = json.loads(row["beacon_json"] or "{}")
                address = (typed_beacon or {}).get("address") or {k: strict.get(k) for k in ("goal", "relation", "constraints")}
                # A first read on empty memory has no address. Only the newly
                # typed proposal can now tell a duplicate from a different use.
                if not metadata or not address["goal"] or not address["relation"]:
                    continue
                if beacon._address_key(address) != beacon._address_key(metadata["address"]):
                    continue
                if not provenance.is_usable(row["id"])["usable"]:
                    continue
            return row["id"]
    return None


# Resolve the situation's class.

RESOLVE_SYSTEM = """[РАЗРЕШЕНИЕ КЛАССА] You resolve task descriptions to situation classes in Era's memory.
Use a two-part "topic.class" key, with kebab-case components or short Russian words.
Known classes:
{known}
If any known class fits the substance of the task, use it. Create a new class
only when none fits. In that case set is_new=true and explain why in one
sentence in why_new. Do not create near duplicates (e.g. web.research when
research.web already exists). Return JSON only: {{"class_key":"...","is_new":bool,
"why_new":"empty or rationale","confidence":0..1,"topic":"one word"}}"""


def known_classes() -> list[str]:
    """List classes which currently contain active memory."""
    return db.memory_rows().classes()


def resolve_class(task_text: str, env: str = "общая", *, rank: Callable[[str, list[tuple[str, str]]], list[tuple[str, float]]] = bm25_rank) -> dict:
    """Resolve a class using previously known classes and the supplied fallback scorer."""
    known = known_classes()
    sys = RESOLVE_SYSTEM.format(known="\n".join(f"- {k}" for k in known) or "- (memory is empty)")
    out = llm.ask_role_json("fa", "fast", sys, f"Task: {task_text}")
    ck = str(out.get("class_key", "общая.прочее")).strip()
    is_new = bool(out.get("is_new", ck not in known))
    rationale = out.get("why_new")
    why_new = rationale.strip() if isinstance(rationale, str) else ""
    # When evidence for a new class is insufficient, select the closest existing class using its key and task text.
    if is_new and known and not why_new:
        ranked = rank(task_text + " " + ck, [(k, k.replace(".", " ").replace("-", " ")) for k in known])
        if ranked:
            db.log("класс.прижат", ck, {"к": ranked[0][0], "причина": "новый без обоснования"})
            ck, is_new = ranked[0][0], False
    if ck not in known and not why_new:
        raise ValueError("new_class_requires_rationale")
    is_new = ck not in known
    return {
        "class_key": ck,
        "is_new": is_new,
        "why_new": why_new,
        "topic": str(out.get("topic", ck.split(".")[0])),
        "confidence": float(out.get("confidence", 0.5)),
    }


# Budgeted retrieval by artifact type across three paths.

READABLE = config.READABLE_ARTIFACT_STATUSES


def slice_for(
    class_key: str,
    env: str = "",
    budget: int | None = None,
    kinds: list[str] | None = None,
    query: str = "",
    agent_env: str = "",
    agent_id: str = "",
    *,
    eligible_versions: dict[str, int] | None = None,
    query_enabled: bool = True,
    situation: dict | None = None,
    trace: dict | None = None,
    rank: Callable[[str, list[tuple[str, str]]], list[tuple[str, float]]] = bm25_rank,
) -> list[dict]:
    """Select a budgeted memory slice. Apply Boolean preconditions before ranking, use the addressed subnet, then consider graph and text alternatives under the delivery limits."""
    situation = current_situation() if situation is None else situation
    if situation is not None:
        from era.experience import beacon_slice

        return beacon_slice.slice_for(
            class_key,
            situation=situation,
            trace=trace,
            env=env,
            budget=budget,
            kinds=kinds,
            query=query,
            agent_env=agent_env,
            agent_id=agent_id,
            eligible_versions=eligible_versions,
            query_enabled=query_enabled,
        )
    from era.experience import envs as envs_mod, provenance, settings

    if type(query_enabled) is not bool:
        raise ValueError("query_enabled must be a boolean")
    if not query_enabled:
        query = ""
    budget = min(budget or settings.get_int("SLICE_DEFAULT_BUDGET"), settings.get_int("SLICE_MAX_BUDGET"))
    store = db.memory_rows()
    ks = kinds or ["знание", "skill", "tool"]
    h = envs_mod.harness_active(agent_env) if agent_env else None
    state = {"tools": (h or {}).get("tools", []), "env": agent_env}

    now = weights.effective_time()
    lineage = store.lineage_ids()

    def _pre_ok(r: dict) -> bool:
        return (
            not r.get("body", "").startswith("Type: fact\n")
            and provenance.within_window(r, now)
            and check_pre(r.get("pre_json", "[]"), state)
            and (r["id"] not in lineage or provenance.is_usable(r["id"], now=now)["usable"])
        )

    # Restrict candidates to the versions admitted for this task.
    # A stale/missing/inapplicable source is a protocol refusal, not a request
    # to silently use its latest version or broaden the eligible corpus.
    allowed = None
    if eligible_versions is not None:
        if (
            type(eligible_versions) is not dict
            or len(eligible_versions) > 256
            or any(not isinstance(aid, str) or not aid.strip() or type(version) is not int or version < 1 for aid, version in eligible_versions.items())
        ):
            raise ValueError("invalid_eligible_versions")
        allowed = {}
        for aid, version in eligible_versions.items():
            record = store.artifact(aid)
            if not record or record["version"] != version:
                raise ValueError(f"eligible_source_version_unavailable: {aid}")
            row = dict(record)
            if row["retired"] or row["status"] not in READABLE or row["kind"] not in ks or not _pre_ok(row):
                raise ValueError(f"eligible_source_not_readable: {aid}")
            allowed[aid] = row

    # First select the functional address and subnet. At scale, full-text search bounds the text candidates before the existing address and weight checks.
    class_pool_n = sum(r["class_key"] == class_key for r in allowed.values()) if allowed is not None else store.candidate_count(ks, READABLE, class_key)
    candidate_pool_n = class_pool_n
    candidate_transport = "direct-sql"
    use_fts = allowed is None and bool(query) and class_pool_n > config.FTS_CANDIDATE_THRESHOLD and db.fts_status()["available"]
    if allowed is not None:
        rows = [dict(r) for r in allowed.values() if r["class_key"] == class_key]
        candidate_transport = "eligible-source-sql"
    elif use_fts:
        rows = db.fts_candidates(query, class_key=class_key, kinds=ks, statuses=READABLE, eligible=_pre_ok, limit=max(config.FTS_CANDIDATE_LIMIT, budget * 8))
        candidate_transport = "postgres-fts"
    else:
        rows = store.candidates(ks, READABLE, class_key)
    n_before_pre = len(rows)
    rows = [r for r in rows if _pre_ok(r)]  # Apply Boolean eligibility filters before ranking.
    n_pre_rejected = n_before_pre - len(rows)
    subnet_top = None
    if query and rows:
        subs: dict[str, list[dict]] = {}
        for r in rows:
            subs.setdefault(r.get("subnet_id") or "_", []).append(r)
        if len(subs) > 1:
            docs = []
            for sid, items in subs.items():
                label = ""
                if sid != "_":
                    label = store.subnet_label(sid)
                docs.append((sid, label + " " + " ".join(i["title"] for i in items)))
            ranked = rank(query, docs)
            if ranked:
                subnet_top = ranked[0][0]
    # Filter by question before weighting. Bound the candidate pool by the delivery budget so highly weighted but unrelated material cannot displace the relevant procedure.
    if query and len(rows) > budget:
        keep = max(budget, 8)
        if len(rows) > keep:
            ranked = rank(query, [(r["id"], f"{r['title']} {r['body']}") for r in rows])
            if ranked:
                top_ids = {rid for rid, _ in ranked[:keep]}
                rows = [r for r in rows if r["id"] in top_ids]
    for r in rows:
        in_top = subnet_top is None or (r.get("subnet_id") or "_") == subnet_top
        r["via"] = "быстрый" if r["status"] == config.ST_CANON else "адрес" if in_top else "адрес-соседняя"
    # Expand through graph edges from the addressed candidates.
    have = {r["id"] for r in rows}
    addressed_ids = frozenset(have)
    if rows and len(rows) < budget:
        frontier = list(have)
        for neighbor in store.neighbors(frontier, READABLE):
            nb = dict(neighbor)
            if nb["id"] not in have and nb["kind"] in ks and _pre_ok(nb) and (allowed is None or nb["id"] in allowed):
                nb["via"] = "глубокий"
                rows.append(nb)
                have.add(nb["id"])
    # Use corpus-wide BM25 for the fallback path.
    if len(rows) < max(1, budget // 2) and query:
        global_pool_n = len(allowed) if allowed is not None else store.candidate_count(ks, READABLE)
        candidate_pool_n = max(candidate_pool_n, global_pool_n)
        global_fts = allowed is None and global_pool_n > config.FTS_CANDIDATE_THRESHOLD and db.fts_status()["available"]
        if allowed is not None:
            raw_pool = [dict(r) for r in allowed.values()]
        elif global_fts:
            raw_pool = db.fts_candidates(
                query,
                exclude_class="",
                kinds=ks,
                statuses=READABLE,
                eligible=lambda r: r["id"] not in have and _pre_ok(r),
                limit=max(config.FTS_CANDIDATE_LIMIT, budget * 8),
            )
            candidate_transport = "postgres-fts"
        else:
            raw_pool = store.candidates(ks, READABLE)
            if candidate_transport == "direct-sql":
                candidate_transport = "python-bm25"
        pool = [r for r in raw_pool if r["id"] not in have and _pre_ok(r)]
        ranked = rank(query, [(p["id"], p["title"] + " " + p["body"]) for p in pool])
        by_id = {p["id"]: p for p in pool}
        for pid, _ in ranked[: budget - len(rows)]:
            item = by_id[pid]
            item["via"] = "резерв-bm25"
            rows.append(item)
    weights.apply_slice_weights(rows, agent_id)
    rows.sort(key=lambda r: (r["status"] != config.ST_CANON, r["via"] == "адрес-соседняя", -r["weight"]))
    # env records where the lesson was acquired. Applicability is decided
    # by pre above; origin alone must not demote compatible knowledge.
    # Graph and fallback results supplement the addressed core. Preserve the order within each tier and let smaller eligible items use unfilled token budget.
    rows.sort(key=lambda r: r["id"] not in addressed_ids)
    # Apply a token budget after the count limit using script-sensitive character estimates.
    tok_budget = settings.get_int("SLICE_BUDGET_TOKENS")
    out: list[dict] = []
    spent = 0
    budget_omitted = []
    for r in rows:
        if len(out) >= budget:
            break
        # A large FA-admitted document participates through a bounded pointer
        # and a query-focused original section. Full text is paged under borrow.
        from era.experience import long_experience

        if store.has_document(r["id"]):
            r = long_experience.preview(r, query)
        txt = r["title"] + r["body"] + (r.get("preconditions") or "")
        if r.get("experience"):
            txt += json.dumps(r["experience"], ensure_ascii=False)
        cyr = sum(1 for ch in txt if "а" <= ch.lower() <= "я" or ch in "ёЁ")
        cpt = 2.5 if cyr > 0.3 * max(1, len(txt)) else 3.5
        est = int(len(txt) / cpt) + 8
        if spent + est > tok_budget:
            # Preserve each source whole. Never remove a rule's tail or let
            # the first oversized lesson silently exceed the token budget.
            budget_omitted.append({"id": r["id"], "est_tokens": est})
            continue
        r["est_tokens"] = est
        out.append(r)
        spent += est
    # Record retrieval-path statistics for the applicability metrics.
    vias: dict[str, int] = {}
    for r in out:
        vias[r["via"]] = vias.get(r["via"], 0) + 1
    db.log(
        "срез.собран",
        class_key,
        {
            "vias": vias,
            "выдано": len(out),
            "токены": spent,
            "отсеяно_pre": n_pre_rejected,
            "token_budget_omitted": budget_omitted,
            "candidate_transport": candidate_transport,
            "candidate_pool_n": candidate_pool_n,
            "query_enabled": query_enabled,
            "eligible_sources_n": len(allowed) if allowed is not None else None,
            "addressed_candidates_n": len(addressed_ids),
            "addressed_delivered_n": sum(r["id"] in addressed_ids for r in out),
            "supplemental_delivered_n": sum(r["id"] not in addressed_ids for r in out),
            "адресный_путь": any(r["via"] != "резерв-bm25" for r in out),
        },
    )
    return out


# Evaluate Boolean preconditions before ranking.


def class_hub(class_key: str, exclude: str = "") -> str | None:
    """Use the freshest canonical artifact as the class hub, otherwise the most recent live artifact."""
    return db.memory_rows().class_hub(class_key, exclude, config.ST_CANON)


def revalidate_material(artifact_id: str, agent_env: str, now: float, facts: dict | None) -> dict:
    """Verify live permissions for a previously selected material before reuse."""
    from . import envs, provenance

    current = db.row_to_dict(db.memory_rows().artifact(artifact_id))
    harness = envs.harness_active(agent_env) or {}
    if (
        not current
        or current["status"] not in READABLE
        or current["retired"]
        or not provenance.within_window(current, now)
        or not provenance.is_usable(artifact_id, state=facts, now=now)["usable"]
        or not check_pre(current.get("pre_json", "[]"), {"env": agent_env, "tools": harness.get("tools", [])})
    ):
        raise ValueError("borrowed_source_changed_or_unavailable")
    return current


def artifact_view(artifact_id: str) -> dict | None:
    """Return the stored artifact and its decoded metadata by ID."""
    a = db.row_to_dict(db.memory_rows().artifact(artifact_id))
    if a:
        a["weights"] = weights.weights_view(artifact_id)
    return a
