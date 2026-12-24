"""Independent checks for non-executable advice. No model or worker can attest a host event."""

from __future__ import annotations

import json
import re

from ..core import batch_policy, worker_report
from ..core.situation_schema import SCOPED_POLICY, valid_catalog_evidence
from hashlib import sha256
from ..experience import beacon, host_steps, practice
from ..foundation import config
from ..foundation.runtime_io import digest, is_sha256

_STEP = re.compile(r"(?i)(?<!\w)(?:step|шаг)\s*#?\s*([1-9][0-9]{0,9})(?![\w/-]|\.\w)")
_ROUTE = re.compile(r"(?i)(?<!\w)(GET|POST|PUT|PATCH|DELETE)\s+(/[^\s,;:()\x60]+)")
_METHOD = re.compile(r"(?<![\w.])(?:apis\.)?([a-z][a-z_0-9]*)\.([a-z][a-z_0-9]*)(?!\w|\.\w)")
_READABLE = (config.ST_VERIFIED, config.ST_PROVEN, config.ST_CANON)


def step_note(item: dict, rows: list[dict]) -> str | None:
    """Return only the observation entailed by a unique signed operation.

    A route can identify one call among several on a step. An application
    name alone can only identify a solitary GET. Neither establishes the
    response contents, Python method name, task outcome or external effect.
    """
    action, quote = item["action"], item["evidence"]
    steps = _STEP.findall(action)
    if len(steps) != 1 or steps != _STEP.findall(quote):
        return None
    n = int(steps[0])
    candidates = [r for r in rows if r["step"] == n]
    routes = _ROUTE.findall(action)
    if routes != _ROUTE.findall(quote) or len(routes) > 1:
        return None
    if routes:
        candidates = [r for r in candidates if r["operation"] == " ".join(routes[0])]
    if len(candidates) != 1:
        return None
    row = candidates[0]
    if row["count"] != 1 or not 200 <= row["status"] < 300 or row["status"] in (202, 207):
        return None
    method, route = row["operation"].split(" ")
    app = route.split("/")[1]
    methods = []
    for field in (action, quote):
        refs = _METHOD.findall(field)
        if any(name != app for name, _ in refs):
            return None
        methods.extend(refs)
        if not routes and not (refs or re.search(rf"(?<![\w.]){re.escape(app)}(?!\w|\.\w)", field)):
            return None
    if len(set(methods)) > 1:
        return None
    if not routes and (method != "GET" or row["status"] != 200 or not row["nonempty"] or row["shape"] not in ("list", "dict", "scalar")):
        return None
    subject = row["operation"] if routes else f"a read from {app}"
    return (
        f"On a previous incomplete task, step {n} received HTTP {row['status']} for {subject}. "
        "Check the current state and prerequisites independently. The response alone does not establish any effect."
    )


def _review_matches(review: dict, draft: dict, binding: str, state: str) -> bool:
    raw = draft["positive_experience"]
    return (
        raw["context_id"] == review["context_id"] == binding
        and review["state"] == state
        and review["questions"] == []
        and (state == "declined" or is_sha256(review["decision_sha256"]))
        and review["review_sha256"] == digest({k: v for k, v in review.items() if k != "review_sha256"})
        and review["experience_sha256"] == digest(raw)
        and review["report_sha256"] == digest(draft)
    )


def _reviewed(donor: dict, sid: str, project: str, operation: str, events: list[dict]) -> tuple[dict, list[str] | None] | None:
    """The owner already verified the event chain and native publication in this same snapshot."""
    report = donor["report"]
    capture = host_steps.checked(donor, donor[host_steps.EVENT])
    observed = []
    reviews = []
    results = []
    for event in events:
        body = json.loads(event["body"])
        if digest(body) != event["digest"]:
            return None
        if event["kind"] == "host_observation" and body.get("event") == host_steps.EVENT:
            if body != capture:
                return None
            observed.append(event["seq"])
        if event["kind"] == "experience_review":
            reviews.append((event["seq"], body))
        if event["kind"] == "task_result":
            if event["event_id"] != "net-report:" + operation or body != report:
                return None
            results.append(event["seq"])
    if len(observed) != 1 or not reviews or len(results) != 1 or not observed[0] < reviews[0][0] <= reviews[-1][0] < results[0]:
        return None
    evidence = reviews[-1][1]
    raw = evidence["draft"]["positive_experience"]
    binding = worker_report.context_id(project, sid, donor["task_id"], donor["agent_id"])
    catalog = evidence.get("catalog")
    requested = {k: report[k] for k in ("outcome", "journal", "result")}
    scope = digest(["net-report:" + operation, binding, donor["borrow_id"], capture])
    if (
        evidence["scope"] != scope
        or evidence["event"] != "net-report:" + operation
        or evidence["draft"] != dict(requested, positive_experience=raw)
        or not _review_matches(evidence["review"], evidence["draft"], binding, "declined" if catalog is not None else "ready")
        or evidence["approved"] != digest([report["outcome"], report["journal"], report["result"], report["experience_candidates"]])
    ):
        return None
    if catalog is None:
        from ..experience.strict_decision import selected as reviewed_items

        return reviewed_items(raw, evidence["review"]), None
    # A signed catalogue is a separate host proposal. It cannot replace any
    # worker-authored item, modify the journal, or inherit the worker's FA review.
    from ..experience import catalog_experience

    selected, approved = catalog_experience.approved_selection(donor, evidence["draft"], catalog)
    if not approved:
        return None
    return dict(context_id=binding, items=selected), approved


def verified_steps(donor: dict, receipt: dict, sid: str, project: str, operation: str, events: list[dict]) -> list[dict]:
    """Bind the final proposal, its literal evidence, admission index, version and signed step."""
    try:
        if donor["report"]["outcome"] not in ("failure", "success") or receipt["state"] != "completed" or receipt["report_accepted"] is not True:
            return []
        verified = _reviewed(donor, sid, project, operation, events)
        if not verified:
            return []
        raw, catalog = verified
        if donor["report"]["outcome"] == "success" and not catalog:
            return []
        records: list[tuple[str, dict]]
        if catalog:
            records = list(zip(catalog, raw["items"], strict=True))
        else:
            proposals: dict[str, tuple[str, dict]] = {}
            # Check each independently without changing the configured report quota.
            for item in raw["items"]:
                body = worker_report.proposals(dict(raw, items=[item]), raw["context_id"], donor["report"]["journal"])[0]
                key = body.rsplit("\nEvidence ", 1)[0].replace("\r\n", "\n")
                proposals.setdefault(key, (body, item))
            records = list(proposals.values())
        if [body for body, _ in records] != donor["report"]["experience_candidates"]:
            return []
        refs = []
        for candidate in receipt["candidates"]:
            if candidate["decision"] != "accepted":
                continue
            aid, version, position = candidate["id"], candidate["version"], candidate["index"]
            ref = dict(id=aid, version=version)
            if (
                ref not in receipt["admitted"]
                or type(version) is not int
                or version < 1
                or type(position) is not int
                or not 0 <= position < len(records)
                or candidate.get("input_positions") != [position]
            ):
                continue
            body, item = records[position]
            if candidate["candidate_sha256"] != digest(body.replace("\r\n", "\n").strip("\n")):
                continue
            note = item["result"] + " " + item["limits"] if catalog else step_note(item, donor[host_steps.EVENT]["rows"])
            if note:
                if catalog:
                    names = [
                        (row["catalog"].partition(".")[0], row["operation"], row["catalog"])
                        for row in donor[host_steps.EVENT]["rows"]
                        if "catalog" in row and item["evidence"].endswith(" " + digest(row))
                    ]
                    if len(names) != 1:
                        continue
                    ref["catalog_app"], ref["catalog_operation"], ref["catalog_names"] = names[0]
                refs.append(dict(ref, source_task_id=donor["task_id"], author_id=donor["agent_id"], body_sha256=digest(body), note=note))
        return refs
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return []


def scoped_apps(failure: dict, text: str) -> tuple[str, ...]:
    """Only public references may survive this unresolved, independently reviewed task."""
    if (
        not valid_catalog_evidence(failure)
        or failure["catalog_evidence"].get("policy") != SCOPED_POLICY
        or failure.get("status") != "unavailable"
        or failure.get("stage") != "situation_encoding"
        or failure.get("reason") != "protocol_failure"
        or failure.get("automatic_retry") is not False
        or not is_sha256(failure.get("response_sha256"))
        or not isinstance(text, str)
        or failure["catalog_evidence"]["task_sha256"] != sha256(text.encode()).hexdigest()
    ):
        return ()
    apps = failure["catalog_evidence"]["apps"]
    # App names are ASCII. Keep Unicode word boundaries outside the literal so
    # names inside longer tokens and casefold lookalikes cannot satisfy a pin.
    if not all(re.search(r"(?<!\w)(?ai:" + re.escape(name) + r")(?!\w)", text) for name in apps):
        return ()
    return tuple(apps)


def live_scope(task: dict, bid: str, env: str, failure: dict | None = None, *, namespace: str = "", sid: str = "") -> dict | None:
    """Rebuild the current exclusion set independently of positive ranking and lexical relevance."""
    from ..experience import beacon_relations, borrows, channel_upgrade
    from ..storage import database as db

    if task.get("borrow_id") != bid or task.get("pending_observation") or task.get("report"):
        return None
    receipt = borrows.delivery_receipt(bid)
    request = receipt["request"]
    if (request["task_id"], request["agent_id"]) != (task["task_id"], task["agent_id"]) or receipt["payload"].get("availability") != failure:
        return None
    apps: tuple[str, ...] = ()
    if failure is not None:
        if (
            not valid_catalog_evidence(failure)
            or task["envelope"].get("eligible_versions") is not None
            or request["eligible_versions"] != {}
            or request["query_enabled"] is not False
            or request["query"]
            or request["refresh_snapshot"]["versions"]
            or request["refresh_snapshot"]["hashes"]
            or receipt["payload"]["artifacts"]
            or not request.get("catalog_snapshot")
        ):
            return None
        proof = failure["catalog_evidence"]
        text = task["envelope"]["text"]
        if "apps" in proof:
            apps = scoped_apps(failure, text)
            # The sealed borrow, current owner and original envelope must all
            # still describe the same task. Never carry a scope to a new borrow.
            if (
                not apps
                or not namespace
                or not sid
                or proof["scope_sha256"] != digest([namespace, sid, task["task_id"]])
                or failure.get("operation_id") != "autonomy-address:" + task["task_id"]
                or task.get("state") != "running"
                or task.get("slice", {}).get("availability") != failure
                or task["slice"].get("borrow_id") != bid
                or task["slice"].get("artifacts") != []
                or task.get("slice_request", {}).get("query") is not None
                or receipt["payload"].get("borrow_id") != bid
                or receipt["payload"].get("artifacts") != []
                or any(request["refresh_snapshot"].get(k) for k in ("contracts", "source_sections", "weights"))
                or request.get("practice_protocol") != practice.PROTOCOL
                or task["envelope"].get("protocol") != practice.PROTOCOL
                or task["envelope"].get("task_id") is not None
                or task["envelope"].get("agent_id") is not None
                or request.get("situation") != task["situation"]
                or task["envelope"].get("situation") != task["situation"]
            ):
                return None
        elif proof["task_sha256"] != sha256(text.encode()).hexdigest() or not re.search(r"(?<!\w)" + re.escape(proof["app"]) + r"(?!\w)", text.lower()):
            return None
    elif request.get("eligible_versions") is not None:
        return None
    situation = beacon.normalize_situation(task["situation"])
    if any(situation.get(k) for k in ("unresolved_discriminators", "selected_address", "route_choices", "batch_restriction")):
        return None
    sources = situation.get("encoding_evidence", {}).get("review", {}).get("sources", [])
    if sources and (len(sources) != 1 or sources[0].get("kind") not in {"app", "application", "service"}):
        return None
    conflicts = situation.get("source_conflicts", {})
    if conflicts:
        evidence = situation.get("encoding_evidence", {}).get("source_conflict_evidence", [])
        if (
            failure is not None
            or len(sources) != 1
            or sources[0]["kind"] != "app"
            or situation["constraints"]
            or not evidence
            or len(evidence) != len(conflicts)
            or {e["artifact_id"]: e["version"] for e in evidence} != conflicts
            or any(e["required_source_quote"] != "source.app.id" or e["fragment_id"] != sources[0]["fragment_id"] for e in evidence)
        ):
            return None
    if any(set(part["constraints"]) - set(situation["constraints"]) for part in situation.get("subquestions", [])):
        return None
    if failure is not None:
        if situation["constraints"] or sources:
            return None
        if apps and any(situation.get(k) for k in ("goal", "relation", "subquestions", "coverage", "encoding_evidence", "facts", "capabilities")):
            return None
        sources = [dict(kind="app", name=name) for name in apps] if apps else [dict(kind="app", name=proof["app"])]
    facts = batch_policy.applicable_facts(situation)
    if failure is not None and any(k.startswith("source.") for k in facts):
        return None
    store = db.memory_rows()
    rows = store.graph_artifacts()
    active = {aid: r for aid, r in rows.items() if r["status"] in config.READABLE_ARTIFACT_STATUSES and not r["retired"]}
    blocks, _, _ = beacon_relations.restrictions(active, facts)
    denied = set(blocks) | set(store.section_ids())
    for edge in store.graph_links():
        if edge["rel"] in {"conflicts", "incompatible", "unresolved_conflict"}:
            denied.update((edge["src"], edge["dst"]))
        if edge["rel"] == "supersedes":
            denied.add(edge["dst"])
    entries = channel_upgrade.record(store, store.address_head())["entries"]
    scope = dict(
        request=request, env=env, facts=facts, denied=denied, constraints=situation["constraints"], entries=entries, sources=sources, conflicts=conflicts
    )
    if apps:
        scope["public_apps"] = apps
    return scope


def source_matches(ref: dict, scope: dict) -> bool:
    """Each reference must be the witnessed catalogue of an explicitly bound application."""
    sources = scope.get("sources", [])
    if "public_apps" in scope:
        apps = scope["public_apps"]
        return (
            len(apps) >= 2
            and sources == [dict(kind="app", name=name) for name in apps]
            and not scope.get("conflicts")
            and not scope.get("constraints")
            and not any(k.casefold().startswith("source.") for k in scope["facts"])
            and ref.get("catalog_app") in apps
            and ref.get("catalog_operation") == "GET /api_docs/api_descriptions"
            and bool(ref.get("note"))
            and is_sha256(ref.get("body_sha256"))
            and bool(ref.get("source_task_id") and ref.get("author_id"))
        )
    if not sources:
        return True
    app = ref.get("catalog_app")
    return (
        len(sources) == 1
        and sources[0].get("kind") in {"app", "application", "service"}
        and isinstance(app, str)
        and bool(app)
        and isinstance(sources[0].get("name"), str)
        and sources[0]["name"].isascii()
        and sources[0]["name"].lower() == app
        and scope["facts"].get("source." + sources[0]["kind"] + ".id", sources[0]["name"]) == sources[0]["name"]
    )


def _reference_conditions(conditions: list[dict], ref: dict, facts: dict) -> bool:
    """Check only the documented service and route of the witnessed read, never grant a task capability."""
    if not ref.get("catalog_app") or not ref.get("catalog_operation"):
        return False
    known = {"source.app.id": ref["catalog_app"], "public api catalogue endpoint": ref["catalog_operation"]}
    for check in conditions:
        key = check["fact"].casefold()
        if check["op"] != "eq" or key not in known or check["value"] != known[key]:
            return False
        if any(k.casefold() == key and v != known[key] for k, v in facts.items()):
            return False
    return True


def applicable(card: dict, scope: dict, ref: dict | None = None, *, fact_task: dict | None = None, statement: str = "") -> bool:
    """A read-only observation cannot deliver a dependency bundle or resolve ambiguity."""
    from ..experience import channel_upgrade, memory

    req = scope["request"]
    if "public_apps" in scope and (not req.get("catalog_snapshot") or not source_matches(ref or {}, scope)):
        return False
    aid = card["id"]
    corpus = req["refresh_snapshot"]
    if "catalog_snapshot" in req:
        if req["catalog_snapshot"].get(aid) != [card["version"], practice.content_hash(card)]:
            return False
    elif corpus["versions"].get(aid) != card["version"] or corpus["hashes"].get(aid) != practice.content_hash(card):
        return False
    if (
        aid in scope["denied"]
        or card["status"] not in _READABLE
        or card["retired"]
        or card["env"] != scope["env"]
        or (
            card["class_key"] != req["class_key"]
            and not (
                scope.get("shared_fact_donor")
                and card["class_key"] == scope["shared_fact_donor"]
                and card.get("author_id") != req.get("agent_id")
                and card["body"].startswith("Type: fact\n")
                and ref is None
                and "catalog_snapshot" not in req
            )
        )
        or card["kind"] not in (req.get("kinds") or ["знание", "skill", "tool"])
        or memory.injection_flags(card["title"] + " " + card["body"])
    ):
        return False
    meta = channel_upgrade.project(card, scope["entries"][aid]) if aid in scope["entries"] else beacon.validate_metadata(json.loads(card["beacon_json"]))
    facts = scope["facts"]
    if scope.get("conflicts"):
        # A display name and its lower-case public catalogue namespace can
        # describe the same past GET. Keep the executable source conflict.
        if (
            scope["conflicts"].get(aid) != card["version"]
            or not ref
            or not source_matches(ref, scope)
            or not _reference_conditions(meta["pre"], ref, facts)
            or not any(c["fact"] == "source.app.id" and c["value"] != scope["sources"][0]["name"] for c in meta["pre"])
        ):
            return False
    identity: set[str] = set()
    if fact_task and meta["pre"] and ref is None and not scope.get("sources") and not scope.get("conflicts") and "catalog_snapshot" not in req:
        from ..core.fact_scope import identity_ids

        identity = identity_ids(card, meta, fact_task, statement)
    return (
        set(meta["address"]["constraints"]) == set(scope["constraints"])
        and not meta["dependencies"]
        and not meta.get("channel_evidence")
        and (
            _reference_conditions(meta["pre"], ref or {}, facts)
            or (
                "catalog_snapshot" not in req
                and all(
                    (c["fact"] not in facts and c.get("id", c["fact"]) in identity) or beacon.evaluate_condition(c, facts)["state"] == "true"
                    for c in meta["pre"]
                )
            )
        )
        and beacon.batch_action_allowed(meta["pre"], facts)
    )
