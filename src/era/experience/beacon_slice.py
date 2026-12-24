"""Dependency-closed beacon slices ranked by author, utility and graph weight."""

from __future__ import annotations
from collections import defaultdict
from collections.abc import Iterable
import hashlib
import json
import math

from ..foundation import config
from ..storage import database as db
from . import settings, weights
from .beacon import batch_action_allowed, evaluate_condition, normalize_situation, validate_metadata
from ..core.batch_policy import applicable_facts, BATCH_KEYS
from . import address_search
from .beacon_addressing import _missing_only, _task_addresses, _worker_guidance


def personalized_graph(nodes: Iterable[str], edges: Iterable[tuple[str, str]], seeds: Iterable[str]) -> dict[str, float]:
    """One PPR projection for both traversal and structural weight."""
    nodes = sorted(set(nodes))
    if not nodes:
        return {}
    have = set(nodes)
    adjacency: dict[str, set[str]] = {aid: set() for aid in nodes}
    for a, b in edges:
        if a in have and b in have and a != b:
            adjacency[a].add(b)
            adjacency[b].add(a)
    seeds = set(seeds) & have or have
    tele = {aid: (1.0 / len(seeds) if aid in seeds else 0.0) for aid in nodes}
    rank = dict(tele)
    for _ in range(config.PPR_ITers):
        nxt = {aid: config.PPR_ALPHA * tele[aid] for aid in nodes}
        dangling = sum(rank[aid] for aid in nodes if not adjacency[aid])
        for aid in nodes:
            nxt[aid] += (1 - config.PPR_ALPHA) * dangling * tele[aid]
            if adjacency[aid]:
                share = (1 - config.PPR_ALPHA) * rank[aid] / len(adjacency[aid])
                for dst in sorted(adjacency[aid]):
                    nxt[dst] += share
        rank = nxt
    maximum = max(rank.values()) or 1.0
    return {aid: rank[aid] / maximum for aid in nodes}


def _tokens(row: dict) -> int:
    # Account for delivered structured constraints and dependencies, too.
    text = row["title"] + row["body"] + row.get("preconditions", "") + row.get("beacon_json", "")
    if row.get("source_section"):
        text += json.dumps(row["source_section"], ensure_ascii=False, sort_keys=True)
    cyr = sum(1 for ch in text if "а" <= ch.lower() <= "я" or ch in "ёЁ")
    return math.ceil(len(text) / (2.5 if cyr > 0.3 * max(1, len(text)) else 3.5)) + 8


def _coverage_plan(
    bundles: dict[str, set[str]],
    obligations: dict[str, set[tuple[str, str]]],
    rows: dict[str, dict],
    budget: int,
    token_budget: int,
) -> list[str]:
    """Reserve feasible whole bundles for distinct actions and explicit coverage.

    Try the least replaceable action first. Backtrack when a cheaper combination
    of alternatives or shared prerequisites fits. On large catalogs fall back
    to marginal coverage in the main loop, which still checks every budget.
    """
    owners: dict[tuple[str, str], list[str]] = defaultdict(list)
    for root, keys in obligations.items():
        for key in keys:
            owners[key].append(root)
    if len(owners) < 2:
        return []
    remaining = max(4096, len(bundles) * 2)

    def search(needed: set[tuple[str, str]], chosen: set[str], tokens: int) -> list[str] | None:
        nonlocal remaining
        if not needed:
            return []
        if remaining <= 0 or len(chosen) >= budget:
            return None
        target = min(needed, key=lambda key: (len(owners[key]), key))
        options = []
        for root in owners[target]:
            remaining -= 1
            extra = bundles[root] - chosen
            if len(chosen) + len(extra) > budget:
                continue
            cost = sum(rows[x]["est_tokens"] for x in extra)
            if cost > tokens:
                continue
            value = math.fsum(rows[x]["weight"] for x in extra)
            options.append((-len(needed & obligations[root]), -value / max(1, cost), cost, root))
        for _, _, cost, root in sorted(options):
            rest = search(needed - obligations[root], chosen | bundles[root], tokens - cost)
            if rest is not None:
                return [root, *rest]
            if remaining <= 0:
                break
        return None

    return search(set(owners), set(), token_budget) or []


def slice_for(
    class_key: str,
    *,
    situation: dict,
    trace: dict | None = None,
    env: str = "",
    budget: int | None = None,
    kinds: Iterable[str] | None = None,
    query: str = "",
    agent_env: str = "",
    agent_id: str = "",
    eligible_versions: dict[str, int] | None = None,
    query_enabled: bool = True,
    weight_snapshot: dict[str, dict[str, float]] | None = None,
    address_revision: str | None = None,
    ranking_snapshot: dict | None = None,
    capture_ranking: dict | None = None,
) -> list[dict]:
    """Return complete dependency bundles; refusals remain in the durable trace."""
    with db.atomic(), address_search.pinned(situation, ranking_snapshot):
        return _slice_for(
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
            weight_snapshot=weight_snapshot,
            address_revision=address_revision,
            ranking_snapshot=ranking_snapshot,
            capture_ranking=capture_ranking,
        )


def _slice_for(
    class_key: str,
    *,
    situation: dict,
    trace: dict | None,
    env: str,
    budget: int | None,
    kinds: Iterable[str] | None,
    query: str,
    agent_env: str,
    agent_id: str,
    eligible_versions: dict[str, int] | None,
    query_enabled: bool,
    weight_snapshot: dict[str, dict[str, float]] | None = None,
    address_revision: str | None = None,
    ranking_snapshot: dict | None = None,
    capture_ranking: dict | None = None,
) -> list[dict]:
    from . import envs, memory

    if trace is not None and not isinstance(trace, dict):
        raise ValueError("invalid_beacon_trace")
    situation = normalize_situation(situation)
    situation["facts"] = applicable_facts(situation)
    if type(query_enabled) is not bool:
        raise ValueError("query_enabled must be a boolean")
    if budget is not None and (type(budget) is not int or budget < 1):
        raise ValueError("invalid_beacon_budget")
    budget = min(budget or settings.get_int("SLICE_DEFAULT_BUDGET"), settings.get_int("SLICE_MAX_BUDGET"))
    token_budget = settings.get_int("SLICE_BUDGET_TOKENS")
    if ranking_snapshot is not None:
        # A later policy may narrow a borrow, never expand its original limits.
        budget = min(budget, ranking_snapshot["item_budget"])
        token_budget = min(token_budget, ranking_snapshot["token_budget"])
    kinds = ["знание", "skill", "tool"] if kinds is None else kinds
    if not isinstance(kinds, list) or not kinds or any(x not in {"знание", "skill", "tool"} for x in kinds):
        raise ValueError("invalid_beacon_kinds")
    query = query if query_enabled else ""
    store = db.memory_rows()
    rows = store.graph_artifacts()
    from .channel_upgrade import record, project

    revision = store.address_head() if address_revision is None else address_revision
    addresses = record(store, revision)["entries"]
    if eligible_versions is not None:
        if type(eligible_versions) is not dict or any(
            not isinstance(a, str) or not a.strip() or type(v) is not int or v < 1 for a, v in eligible_versions.items()
        ):
            raise ValueError("invalid_eligible_versions")
        for aid, version in eligible_versions.items():
            if aid not in rows or rows[aid]["version"] != version:
                raise ValueError(f"eligible_source_version_unavailable: {aid}")
    h = envs.harness_active(agent_env) if agent_env else None
    # The actual harness gates callable tools. Claimed capabilities cannot expand it.
    runtime_state = {"env": agent_env, "tools": (h or {}).get("tools", [])}
    reasons, metadata, accepted = {}, {}, {}
    now = weights.effective_time()
    sections = store.section_ids()
    from . import provenance

    from ..core.read_policy import single_read

    from ..core.read_paraphrase import is_semantic

    read_only = single_read(situation) or is_semantic(situation)
    lineage = store.lineage_ids()
    for aid, row in rows.items():
        issue: list[dict] = []
        if situation.get("source_conflicts", {}).get(aid) == row["version"]:
            issue.append({"reason": "incompatible_required_source"})
        if eligible_versions is not None and aid not in eligible_versions:
            issue.append({"reason": "outside_eligible_versions"})
        if row["retired"] or row["status"] not in memory.READABLE:
            issue.append({"reason": "not_readable"})
        if row["kind"] not in kinds:
            issue.append({"reason": "kind_not_admitted"})
        if not provenance.within_window(row, now):
            issue.append({"reason": "outside_validity_window"})
        if not memory.check_pre(row.get("pre_json", "[]"), runtime_state):
            issue.append({"reason": "runtime_precondition_not_satisfied"})
        try:
            meta = project(row, addresses[aid]) if aid in addresses else validate_metadata(json.loads(row.get("beacon_json", "{}")))
            if read_only or "claim" in meta or row.get("body", "").startswith("Type: fact\n"):
                issue.append({"reason": "read_only_fact"})
            # Long sources are exact-range artifacts with distinct addresses.
            # Their accepted cross-range requirements use the same all-or-none
            # dependency closure as ordinary execution dependencies.
            from . import long_experience

            source_ref = long_experience.section_reference(aid) if aid in sections else None
            if source_ref:
                row["source_section"] = source_ref
                row["experience"] = long_experience.complete_pointer(row)
                for dependency in source_ref["dependencies"]:
                    if dependency not in meta["dependencies"]:
                        meta["dependencies"].append(dependency)
            metadata[aid] = meta
            if situation.get("batch_restriction") and any(c["fact"] in BATCH_KEYS for c in meta["pre"]):
                issue.append({"reason": "batch_restricted", "detail": situation["batch_restriction"]})
            for condition in meta["pre"]:
                check = evaluate_condition(condition, situation["facts"])
                if check["state"] != "true":
                    issue.append({**check, "detail": check.get("reason"), "reason": "semantic_precondition"})
            if not issue and not batch_action_allowed(meta["pre"], situation["facts"]):
                issue.append({"reason": "batch_action_binding_required"})
        except (ValueError, TypeError, KeyError):
            issue.append({"reason": "missing_or_invalid_beacon_contract"})
        # Provenance is validated independently of execution dependencies.
        usable = provenance.is_usable(aid, state=situation["facts"], now=now) if aid in lineage else None
        if usable and not usable["usable"]:
            issue.append({"reason": "derivative_not_usable", "provenance": usable})
        if issue:
            reasons[aid] = issue
        else:
            accepted[aid] = row

    # Resolve on admitted addresses even when a missing precondition prevents use.
    addressable = {
        aid: meta
        for aid, meta in metadata.items()
        if not any(
            e["reason"]
            in {
                "read_only_fact",
                "outside_eligible_versions",
                "not_readable",
                "ineligible_training_origin",
                "incompatible_required_source",
                "outside_validity_window",
                "runtime_precondition_not_satisfied",
                "derivative_not_usable",
                "kind_not_admitted",
            }
            for e in reasons.get(aid, [])
        )
    }
    resolution, routes = _task_addresses(situation, addressable)
    roots = [aid for aid in resolution["artifact_ids"] if aid in accepted]
    initial_state = resolution["state"]
    fallback_reason = None
    lexical: dict[str, float] = {}
    pending_exact = any(_missing_only(reasons.get(a)) for a in resolution["preview_ids"])
    if (
        not roots
        and query
        and situation["allow_fallback"]
        and not address_search.active(situation)
        and initial_state != "ambiguous"
        and not pending_exact
        # A conflicting or unknown fact at an exact address is not a request
        # to substitute an unrelated card with a few overlapping words.
        and not any(reason["reason"] == "semantic_precondition" for aid in resolution["artifact_ids"] for reason in reasons.get(aid, ()))
        and not situation.get("selected_address")
        and not situation.get("unresolved_discriminators")
    ):
        ranked = memory.bm25_rank(query, [(aid, r["title"] + " " + r["body"]) for aid, r in accepted.items()])
        # A lexical match cannot introduce a channel that is absent from the task.
        compatible = {aid for aid in accepted if set(metadata[aid]["address"]["constraints"]) <= set(situation["constraints"])}
        exact = {aid for aid in compatible if set(metadata[aid]["address"]["constraints"]) == set(situation["constraints"])}
        roots = [aid for aid, score in ranked if score > 0 and aid in compatible]
        if exact.intersection(roots):
            roots = [aid for aid in roots if aid in exact]
        elif not roots:
            # If only the excluded channel matched lexically, an exact sibling may still answer.
            goals = {
                metadata[aid]["address"]["goal"]
                for aid, score in ranked
                if score > 0 and aid not in compatible and metadata[aid]["address"]["relation"] == situation["relation"]
            }
            if len(goals) == 1:
                roots = sorted(
                    aid for aid in exact if metadata[aid]["address"]["relation"] == situation["relation"] and metadata[aid]["address"]["goal"] in goals
                )
        if roots:
            lexical = dict(ranked)
            fallback_reason = "address_has_no_applicable_roots" if initial_state == "resolved" else initial_state
            resolution["state"] = "fallback"
    links = store.graph_links()
    from . import beacon_relations

    relation_universe = {
        aid: row
        for aid, row in rows.items()
        if aid in metadata and all(reason["reason"] in {"semantic_precondition", "kind_not_admitted"} for reason in reasons.get(aid, []))
    }
    relation_blocked, relation_trace, relation_edges = beacon_relations.restrictions(relation_universe, situation["facts"])
    for aid, blocks in relation_blocked.items():
        reasons.setdefault(aid, []).extend(blocks)
        accepted.pop(aid, None)
    conflicts = {
        frozenset((r["src"], r["dst"]))
        for r in links
        if r["rel"] in {"conflicts", "incompatible", "unresolved_conflict"} and r["src"] in accepted and r["dst"] in accepted
    }
    conflicted = set().union(*conflicts) if conflicts else set()
    for aid in conflicted:
        reasons.setdefault(aid, []).append({"reason": "unresolved_applicable_conflict"})
        accepted.pop(aid, None)
    roots = [aid for aid in roots if aid in accepted]
    # Freeze ranking inputs, not the eligibility decision. Re-evaluate the live
    # relation scopes above, including every current restriction and conflict.
    if ranking_snapshot is None:
        history = store.verified_history(agent_id) if agent_id else set()
        edges = [(r["src"], r["dst"]) for r in links if r["rel"] not in {"supersedes", "conflicts", "incompatible", "unresolved_conflict"}]
        coefficients = {name: settings.get(name) for name in ("W_FLOOR", "W_AUTHOR", "W_UTILITY", "W_STRUCT")}
        if capture_ranking is not None:
            if address_search.active(situation):
                capture_ranking["search_version"] = address_search.VERSION
            capture_ranking.update(
                history=sorted(history),
                edges=[list(pair) for pair in edges],
                relation_ids=[r["id"] for r in relation_trace],
                coefficients=coefficients,
                item_budget=budget,
                token_budget=token_budget,
            )
        edges.extend(relation_edges)
    else:
        history = set(ranking_snapshot["history"])
        edges = [(src, dst) for src, dst in ranking_snapshot["edges"]]
        coefficients = ranking_snapshot["coefficients"]
        relation_ids = set(ranking_snapshot["relation_ids"])
        edges.extend((r["src"], r["dst"]) for r in relation_trace if r["id"] in relation_ids and r["scope_state"] == "true" and r["relation"] != "conflict")
    for aid in accepted:
        edges.extend((aid, d["artifact_id"]) for d in metadata[aid]["dependencies"])
    projection = personalized_graph(accepted, edges, set(roots) | (history & set(accepted)))
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for stat in store.borrower_votes() if weight_snapshot is None else ():
        counts[stat["artifact_id"]][stat["failed"]] += 1
    authors = {}
    penalty = settings.get("PRACTICE_FAILURE_WEIGHT")
    for aid, row in accepted.items():
        if weight_snapshot is not None:
            if aid not in weight_snapshot:
                raise ValueError("reborrow_weight_snapshot_incomplete")
            author, utility = weight_snapshot[aid]["author"], weight_snapshot[aid]["utility"]
        else:
            key = (row["author_id"], weights.topic_of(row))
            if key not in authors:
                authors[key] = weights.author_score(*key, now=now)
            author = authors[key]
            utility = (
                weights.w_actuality(row.get("valid_from"), row.get("valid_until"), now=now)
                if row["kind"] == "знание"
                else weights.w_practice(*counts[aid], setting=lambda _: penalty)
            )
        struct = projection.get(aid, 0.0)
        total = max(coefficients["W_FLOOR"], coefficients["W_AUTHOR"] * author + coefficients["W_UTILITY"] * utility + coefficients["W_STRUCT"] * struct)
        row.update(
            weight=total,
            weights={"w_author": author, "w_utility": utility, "w_struct": struct, "total": total},
            est_tokens=_tokens(row),
            beacon=(json.loads(row["beacon_json"]) if row.get("source_section") else metadata[aid]),
        )

    dependencies_satisfied, unmet = [], []
    bundles = {}
    for root in roots:
        group, errors = set(), []

        def visit(aid: str, expected: int) -> None:
            if aid not in accepted or accepted[aid]["version"] != expected:
                errors.append(
                    {"root": root, "artifact_id": aid, "expected_version": expected, "reasons": reasons.get(aid, [{"reason": "missing_or_wrong_version"}])}
                )
                return
            if aid in group:
                return
            group.add(aid)
            for dep in metadata[aid]["dependencies"]:
                if "satisfied_by" in dep and evaluate_condition(dep["satisfied_by"], situation["facts"])["state"] == "true":
                    dependencies_satisfied.append({"root": root, "source": aid, **dep})
                else:
                    visit(dep["artifact_id"], dep["version"])

        visit(root, accepted[root]["version"])
        if errors:
            unmet.extend(errors)
        else:
            bundles[root] = group

    # A distinct action is an obligation even if the caller supplied no tags.
    requested = set(situation["coverage"])
    covers = {
        root: {tag for x in group for tag in (*metadata[x]["coverage"], *metadata[x]["address"]["constraints"])} & requested for root, group in bundles.items()
    }
    obligations = {
        root: {("action", r["route_id"]) for r in routes if not group.isdisjoint(r["artifact_ids"])} | {("tag", tag) for tag in covers[root]}
        for root, group in bundles.items()
    }
    owners = {tag: {root for root in bundles if tag in covers[root]} for tag in requested}
    protected = {next(iter(ids)) for ids in owners.values() if len(ids) == 1}
    plan = [] if lexical else _coverage_plan(bundles, obligations, accepted, budget, token_budget)
    priorities = {root: index for index, root in enumerate(plan)}
    covered: set[tuple[str, str]] = set()
    selected: set[str] = set()
    selected_roots: list[str] = []
    omitted: list[dict] = []
    channel_contracts: set[str] = set()
    while bundles:

        def order(root: str) -> tuple:
            marginal = bundles[root] - selected
            cost = sum(accepted[x]["est_tokens"] for x in marginal)
            value = math.fsum(accepted[x]["weight"] for x in marginal)
            gain = obligations[root] - covered
            return (
                priorities.get(root, len(plan)),
                -lexical.get(root, 0.0),
                -sum(kind == "action" for kind, _ in gain),
                root not in protected,
                -len(gain),
                -value / max(1, cost),
                -projection.get(root, 0.0),
                root,
            )

        root = min(bundles, key=order)
        group = bundles.pop(root)
        contract = metadata[root]
        row = accepted[root]
        channel_identity = None
        if contract.get("channel_evidence") and not row.get("source_section") and root not in lineage:
            # Two phrasings of one channel do not add coverage on their own.
            # Use the ranked root, preserving distinct formal requirements and dependencies.
            channel_identity = json.dumps(
                [row["kind"], row.get("pre_json"), row.get("preconditions"), {k: v for k, v in contract.items() if k != "channel_evidence"}], sort_keys=True
            )
            if channel_identity in channel_contracts:
                continue
        addition = group - selected
        cost = sum(accepted[x]["est_tokens"] for x in addition)
        spent = sum(accepted[x]["est_tokens"] for x in selected)
        if len(selected | group) > budget or spent + cost > token_budget:
            omitted.append(
                {
                    "root": root,
                    "required_ids": sorted(group),
                    "extra_tokens": cost,
                    "reason": "dependency_bundle_exceeds_budget",
                    "protected_coverage": root in protected,
                }
            )
            continue
        if channel_identity is not None:
            channel_contracts.add(channel_identity)
        selected.update(group)
        covered.update(obligations[root])
        selected_roots.append(root)
    out = []
    for aid in sorted(selected, key=lambda x: (-(lexical.get(x, 0.0) if x in roots else 0.0), -projection.get(x, 0.0), x)):
        row = accepted[aid]
        row["via"] = "резерв-bm25" if resolution["state"] == "fallback" and aid in roots else "адрес" if aid in roots else "зависимость"
        row["content_sha256"] = hashlib.sha256(row["body"].encode("utf-8")).hexdigest()
        out.append(row)
    delivered_coverage = set().union(*(set(metadata[x]["coverage"]) for x in selected)) if selected else set()
    # A time carried in an accepted address is covered even if the labels
    # list does not repeat it. A channel alone cannot satisfy that deadline.
    declared = {term for aid in selected for term in metadata[aid]["address"]["constraints"]}
    missing_coverage = sorted(requested - delivered_coverage - declared)
    addressed_blocked = {aid: reasons[aid] for aid in resolution["artifact_ids"] if aid in reasons}
    # Retain all rejections for audit. A known-false input predicate on a
    # sibling, e.g. CSV vs XLSX, is not a missing fact on the selected plan.
    alternatives = {aid for r in routes if not selected.isdisjoint(r["artifact_ids"]) for aid in r["artifact_ids"]}
    inapplicable = {
        aid
        for aid, issues in addressed_blocked.items()
        if aid in alternatives and all(i["reason"] == "semantic_precondition" and i["state"] == "false" for i in issues)
    }
    graph_revision = hashlib.sha256(
        json.dumps(
            {
                "artifacts": [
                    {key: r.get(key) for key in ("id", "version", "retired", "status", "beacon_json", "pre_json", "valid_from", "valid_until")}
                    for r in rows.values()
                ],
                "links": links,
                "accepted_relations": relation_trace,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    detail = {
        "schema": "beacon-trace-v1",
        "resolution": resolution,
        "initial_resolution_state": initial_state,
        "fallback_reason": fallback_reason,
        "situation": situation,
        "relation_checks": relation_trace,
        "eligible_versions": eligible_versions,
        "precondition_rejections": reasons,
        "unmet_dependencies": unmet,
        "state_satisfied_dependencies": dependencies_satisfied,
        "budget_omitted": omitted,
        "missing_coverage": missing_coverage,
        "addressed_but_blocked": addressed_blocked,
        "known_inapplicable_alternatives": sorted(inapplicable),
        "complete_for_known_graph": bool(out) and not (unmet or omitted or missing_coverage or addressed_blocked.keys() - inapplicable),
        "completeness_does_not_establish_task_sufficiency": True,
        "ppr_projections": 1,
        "ppr_seeds": sorted(set(roots) | (history & set(accepted))),
        "selected_roots": selected_roots,
        "delivered_versions": {r["id"]: r["version"] for r in out},
        "spent_tokens": sum(r["est_tokens"] for r in out),
        "token_budget": token_budget,
        "item_budget": budget,
        "candidate_count": len(accepted),
        "graph_revision": graph_revision,
    }
    detail["worker_guidance"] = _worker_guidance(
        resolution, situation, rows, metadata, reasons, links, items_left=budget - len(out), tokens_left=token_budget - detail["spent_tokens"]
    )
    detail["task_routes"] = routes
    if revision:
        detail["address_revision"] = revision
        detail["effective_addresses"] = {a: metadata[a]["address"] for a in sorted(selected) if a in addresses}
        detail["graph_revision"] = hashlib.sha256((graph_revision + revision).encode()).hexdigest()
    unresolved = [r for r in routes if not set(r["artifact_ids"]).intersection(selected)]
    if unresolved and situation.get("encoding_evidence", {}).get("schema") == "beacon-situation-encoding-v4":
        detail["complete_for_known_graph"] = False
        detail["missing_actions"] = [{"route_id": r["route_id"], "state": r["state"]} for r in unresolved]
        upgrades = [{"route_id": r["route_id"], **r["address_upgrade"]} for r in unresolved if r.get("address_upgrade")]
        if upgrades:
            detail["address_upgrades"] = upgrades
    if initial_state == "resolved":
        # Offer one outstanding choice alongside the union of resolved routes. It
        # competes for the same response budget as diagnostics already selected.
        previews = detail["worker_guidance"]["conditional_previews"]
        remain_items = budget - len(out) - len(previews)
        remain_tokens = token_budget - detail["spent_tokens"] - sum(len(json.dumps(x, ensure_ascii=False).encode()) for x in previews)
        for route in routes:
            if route["state"] == "ambiguous":
                clarify = _worker_guidance(route, situation, rows, metadata, reasons, links, items_left=remain_items, tokens_left=remain_tokens)[
                    "clarification"
                ]
                if clarify:
                    detail["worker_guidance"]["clarification"] = clarify
                    break
    if trace is not None:
        trace.update(detail)
    db.log("срез.собран", class_key, detail)
    return out
