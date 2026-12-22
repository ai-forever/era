"""Create version-bound borrows and close them with application evidence. A missed return expires the borrow and does not establish an artifact failure."""

from __future__ import annotations

import json
import hashlib

from ..storage import database as db
from . import memory, weights, operations
from .beacon import has_beacon
from ..foundation.runtime_io import is_sha256
from ..core.situation_schema import valid_catalog_evidence, valid_disagreement_fields


def _pin_context(value: dict) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    key = hashlib.sha256(payload.encode()).hexdigest()
    db.borrow_records().pin_context(key, payload)
    return key


def _context(key: str) -> dict:
    payload = db.borrow_records().load_context(key)
    if hashlib.sha256(payload.encode()).hexdigest() != key:
        raise ValueError("borrow_context_digest_mismatch")
    return json.loads(payload)


def _compact_trace(trace: dict) -> None:
    """Keep live decisions visible. Retain the complete exclusion set by immutable reference."""
    reasons = trace.get("precondition_rejections", {})
    large = {}
    for field in ("eligible_versions", "ppr_seeds", "relation_checks"):
        if len(trace.get(field) or ()) > 128:
            large[field] = trace.pop(field)
    if len(reasons) > 128:
        relevant = set(trace["resolution"]["artifact_ids"]) | {row["artifact_id"] for row in trace["unmet_dependencies"]}
        large["precondition_rejections"] = reasons
        trace["precondition_rejections"] = {k: v for k, v in reasons.items() if k in relevant}
    if large:
        trace["diagnostics_sha256"] = _pin_context(large)


def _visible_guidance(trace: dict, borrow_id: str, revision: int) -> dict[str, object]:
    from . import practice

    result: dict = dict(trace.get("worker_guidance", {"conditional_previews": [], "clarification": None}))
    if trace.get("address_upgrades"):
        result["address_upgrades"] = trace["address_upgrades"]
    if trace.get("missing_actions"):
        result["missing_actions"] = trace["missing_actions"]
        result["ready_to_execute"] = False
        if trace.get("selected_roots"):
            result["partial_instruction"] = True
        if not result.get("clarification"):
            result["action_resolution"] = "address_upgrade_required" if trace.get("address_upgrades") else "no_eligible_confirmed_address"
    if trace.get("missing_coverage"):
        result["missing_coverage"] = list(trace["missing_coverage"])
        result["partial_instruction"] = True
        result["ready_to_execute"] = False
    if result["clarification"]:
        prompt = result["clarification"]
        result["clarification"] = {**prompt, "clarification_id": practice.digest([borrow_id, revision, prompt])}
    return result


def open_borrow(
    agent_id: str,
    class_key: str,
    env: str = "",
    budget: int | None = None,
    kinds: list[str] | None = None,
    query: str = "",
    task_id: str | None = None,
    *,
    eligible_versions: dict[str, int] | None = None,
    query_enabled: bool = True,
    protocol: str | None = None,
    situation: dict | None = None,
    unavailable: dict | None = None,
) -> dict:
    """Selection, version listing and exact delivery receipt commit together."""
    with db.atomic():
        return _open_borrow(
            agent_id,
            class_key,
            env,
            budget,
            kinds,
            query,
            task_id,
            eligible_versions=eligible_versions,
            query_enabled=query_enabled,
            protocol=protocol,
            situation=situation,
            unavailable=unavailable,
        )


def _open_borrow(
    agent_id: str,
    class_key: str,
    env: str = "",
    budget: int | None = None,
    kinds: list[str] | None = None,
    query: str = "",
    task_id: str | None = None,
    *,
    eligible_versions: dict[str, int] | None = None,
    query_enabled: bool = True,
    protocol: str | None = None,
    situation: dict | None = None,
    unavailable: dict | None = None,
) -> dict:
    from . import settings, practice

    selected_protocol = practice.protocol(protocol)
    if selected_protocol == practice.PROTOCOL and not isinstance(situation, dict):
        raise ValueError("addressed borrow requires explicit situation")
    if unavailable is not None:
        if (
            selected_protocol != practice.PROTOCOL
            or not isinstance(unavailable, dict)
            or ("catalog_evidence" in unavailable and (eligible_versions is not None or not valid_catalog_evidence(unavailable)))
            or set(unavailable) - {"catalog_evidence"}
            not in (
                {"status", "reason", "stage", "response_sha256", "automatic_retry"},
                {"status", "reason", "stage", "response_sha256", "automatic_retry", "error_code", "operation_id"},
                {"status", "reason", "stage", "response_sha256", "automatic_retry", "error_code", "operation_id", "disagreement_fields"},
            )
            or (
                "disagreement_fields" in unavailable
                and (unavailable["error_code"] != "independent_readings_disagree" or not valid_disagreement_fields(unavailable["disagreement_fields"]))
            )
            or (
                "operation_id" in unavailable
                and (
                    unavailable["error_code"] not in ("response_schema", "unsupported_situation", "independent_readings_disagree", "rate_limit")
                    or not isinstance(unavailable["operation_id"], str)
                    or not unavailable["operation_id"]
                )
            )
            or unavailable["status"] != "unavailable"
            or unavailable["reason"] != "protocol_failure"
            or unavailable["stage"] != "situation_encoding"
            or unavailable["automatic_retry"] is not False
            or (
                unavailable["response_sha256"] is not None
                if unavailable.get("error_code") == "rate_limit"
                else not is_sha256(unavailable["response_sha256"])
                and not (unavailable.get("error_code") == "response_schema" and unavailable["response_sha256"] is None)
            )
        ):
            raise ValueError("invalid_unavailable_delivery")
        # No address is invented and no search fallback is allowed. Pin an
        # empty corpus so later observation refresh cannot upgrade this failure.
        eligible_versions, query_enabled, query = {}, False, ""
    ag = db.borrow_records().agent_environment(agent_id)
    selection_trace: dict = {}
    from . import beacon_slice

    ranking: dict = {}
    addressed = selected_protocol == practice.PROTOCOL
    strict_args: dict = {"situation": situation, "trace": selection_trace, "capture_ranking": ranking} if addressed else {}
    select = beacon_slice.slice_for if addressed else memory.slice_for
    arts = select(
        class_key,
        budget=budget,
        kinds=kinds,
        query=query,
        agent_id=agent_id,
        agent_env=ag["env"] if ag else "",
        eligible_versions=eligible_versions,
        query_enabled=query_enabled,
        **strict_args,
    )
    bid = db.new_id("brw")
    store = db.borrow_records()
    listing = [{"id": a["id"], "version": a["version"], "via": a["via"]} for a in arts]
    store.open(
        bid,
        agent_id,
        task_id,
        json.dumps(listing, ensure_ascii=False),
        budget or settings.get_int("SLICE_DEFAULT_BUDGET"),
        db.now(),
        db.now() + settings.get("BORROW_TTL_HOURS") * 3600,
        int(not operations.held_out()),
        selected_protocol,
    )
    db.log("заимствование.открыто", bid, {"агент": agent_id, "класс": class_key, "артефактов": len(arts)})
    slim = []
    for a in arts:
        item = {
            "id": a["id"],
            "kind": a["kind"],
            "title": a["title"],
            "body": a["body"],
            "preconditions": a["preconditions"],
            "version": a["version"],
            "status": a["status"],
            "origin": a.get("origin") or "опыт",
            "weight": round(a["weight"], 3),
            "via": a["via"],
        }
        if a.get("experience"):
            item["experience"] = a["experience"]
        if a.get("source_section"):
            item["source_section"] = a["source_section"]
        if selected_protocol == practice.PROTOCOL:
            item["beacon"] = json.loads(a.get("beacon_json") or "{}")
            item["content_sha256"] = practice.content_hash(item)
        if memory.injection_flags(a["title"] + " " + a["body"]):
            item["warning"] = memory.INJECTION_WARNING
        if a["kind"] in ("skill", "tool"):
            # Check the skill version when delivering its contract.
            newer = store.successor(a["id"])
            item["contract"] = {
                "version": a["version"],
                "is_latest": newer is None,
                "newer_candidate": newer["id"] if newer else None,
                "scope": json.loads(a.get("pre_json") or "[]"),
            }
        slim.append(item)
    payload: dict[str, object] = {
        "borrow_id": bid,
        "artifacts": slim,
        "note": "After applying the experience, close the borrow with its outcome using era_close_borrow.",
    }
    if unavailable is not None:
        payload["availability"] = dict(unavailable)
    if selected_protocol == practice.PROTOCOL:
        payload.update(
            practice_protocol=selected_protocol,
            selection_trace=selection_trace,
            report_contract={"schema": selected_protocol, "task_outcome_is_not_artifact_outcome": True, "unreported_material": "unscored"},
        )
        payload.update(_visible_guidance(selection_trace, bid, 0))
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    request = {
        "agent_id": agent_id,
        "task_id": task_id,
        "class_key": class_key,
        "budget": budget or settings.get_int("SLICE_DEFAULT_BUDGET"),
        "kinds": kinds,
        "query": query if query_enabled else "",
        "query_enabled": query_enabled,
        "eligible_versions": eligible_versions,
    }
    if selected_protocol == practice.PROTOCOL:
        request.update(practice_protocol=selected_protocol, situation=situation)
        # Freeze the eligible corpus and rank inputs at original delivery. Later
        # observation refresh cannot learn from another episode in this round.
        versions, hashes, frozen_weights, contracts, sections = {}, {}, {}, {}, {}
        from . import long_experience

        live = list(store.active_artifacts())
        source_ids = db.memory_rows().section_ids()
        counts = {}
        for start in range(0, len(live), 1024):
            counts.update(db.practice_records().borrower_counts([item["id"] for item in live[start : start + 1024]], addressed=True))
        authors = {}
        now = weights.effective_time()
        penalty = settings.get("PRACTICE_FAILURE_WEIGHT")
        if unavailable and unavailable.get("catalog_evidence"):
            # Separate immutable upper bound for signed public references only.
            # No version is added to the selector, plan or refresh corpus.
            request["catalog_sha256"] = _pin_context(
                {
                    r["id"]: [r["version"], practice.content_hash(dict(r))]
                    for r in live
                    if r["status"] in memory.READABLE
                    and r["class_key"] == class_key
                    and r["id"] not in source_ids
                    and ag is not None
                    and r["env"] == ag["env"]
                    and not r["retired"]
                    and has_beacon(dict(r))
                }
            )
        for raw in live:
            item = dict(raw)
            if item["status"] not in memory.READABLE or eligible_versions is not None and item["id"] not in eligible_versions:
                continue
            if not has_beacon(item):
                continue
            if any(
                r.get("reason")
                in {
                    "outside_eligible_versions",
                    "not_readable",
                    "ineligible_training_origin",
                    "kind_not_admitted",
                    "outside_validity_window",
                    "runtime_precondition_not_satisfied",
                    "missing_or_invalid_beacon_contract",
                }
                for r in selection_trace.get("precondition_rejections", {}).get(item["id"], [])
            ):
                continue
            versions[item["id"]] = item["version"]
            hashes[item["id"]] = practice.content_hash(item)
            contracts[item["id"]] = json.loads(item["beacon_json"])
            source_section = long_experience.section_reference(item["id"]) if item["id"] in source_ids else None
            if source_section:
                sections[item["id"]] = source_section
            key = (item["author_id"], weights.topic_of(item))
            if key not in authors:
                authors[key] = weights.author_score(*key, now=now)
            frozen_weights[item["id"]] = {
                "author": authors[key],
                "utility": weights.w_actuality(item.get("valid_from"), item.get("valid_until"), now=now)
                if item["kind"] == "знание"
                else weights.w_practice(*counts.get(item["id"], (0, 0)), setting=lambda _: penalty),
            }
        request["refresh_sha256"] = _pin_context(
            {"versions": versions, "hashes": hashes, "contracts": contracts, "source_sections": sections, "ranking": ranking}
        )
        request["weights_sha256"] = _pin_context(frozen_weights)
        if eligible_versions:
            request["eligible_sha256"] = _pin_context(eligible_versions)
            request.pop("eligible_versions")
        _compact_trace(selection_trace)
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    store.save_delivery(
        bid, serialized, hashlib.sha256(serialized.encode("utf-8")).hexdigest(), json.dumps(request, ensure_ascii=False, sort_keys=True), db.now()
    )
    if selected_protocol == practice.PROTOCOL:
        from . import trajectory

        expiration = store.expiration(bid)
        if expiration is None:
            raise RuntimeError("borrow_expiration_missing")
        expires = expiration["expires_at"]
        trajectory.open_plan(bid, payload, expires_at=expires)
        from . import beacon

        assert situation is not None  # Validated at admission.
        initial = beacon.normalize_situation(situation)
        proofs = initial["fact_evidence"]
        if any(initial["facts"].get(k) is not None for k in proofs):
            bound = {**initial, "facts": {k: initial["facts"][k] for k in proofs}}
            witness = {"namespace": "borrow-initial", "event_id": bid, "sha256": practice.digest(bound)}
            trajectory.observe_facts(bid, bound, witness)
    return payload


def borrow_slice_for_task(
    agent_id: str,
    task_id: str,
    budget: int = 0,
    kinds: list[str] | None = None,
    query: str | None = None,
    *,
    query_enabled: bool = True,
    eligible_versions: dict[str, int] | None = None,
    protocol: str | None = None,
    situation: dict | None = None,
    unavailable: dict | None = None,
) -> dict:
    """Validate that the task belongs to the requesting agent."""
    from . import fa

    with db.atomic():
        a = fa.passport_view(agent_id)
        if not a:
            return {"error": f"Agent not found: {agent_id}"}
        if a.get("status") not in ("активен", "служебный", "вытеснен"):
            return {"error": f"Agent {agent_id} is inactive (status: {a.get('status')})"}
        t = db.borrow_records().task(task_id)
        if not t:
            return {"error": f"Task '{task_id}' was not found. Call era_submit_task first, then use its ID to borrow experience."}
        if t["agent_id"] != agent_id:
            owner = t["agent_id"] or "(unassigned: call era_assemble_agent first)"
            return {"error": f"Task {task_id} is assigned to {owner}. Borrowing as {agent_id} was denied."}
        if t["status"] == "закрыта":
            return {"error": f"Task {task_id} is already closed"}
        effective_query = (query or t["text"] or a["mission"]) if query_enabled else ""
        return open_borrow(
            agent_id,
            a["class_key"],
            budget=budget or None,
            kinds=kinds,
            query=effective_query,
            task_id=task_id,
            query_enabled=query_enabled,
            eligible_versions=eligible_versions,
            protocol=protocol,
            situation=situation,
            unavailable=unavailable,
        )


def delivery_receipt(borrow_id: str) -> dict:
    """Read the immutable delivered bytes of the borrow.

    This is provenance, not proof of native task success or Era verification.
    """
    store = db.borrow_records()
    row = store.delivery(borrow_id)
    if not row:
        raise ValueError("borrow_delivery_unavailable")
    value = dict(row)
    if hashlib.sha256(value["payload_json"].encode("utf-8")).hexdigest() != value["payload_sha256"]:
        raise ValueError("borrow_delivery_digest_mismatch")
    payload = json.loads(value["payload_json"])
    borrow = store.artifact_ids(borrow_id)
    listing = [{"id": a["id"], "version": a["version"], "via": a["via"]} for a in payload["artifacts"]]
    if payload["borrow_id"] != borrow_id or not borrow or json.loads(borrow["artifact_ids"]) != listing:
        raise ValueError("borrow_delivery_listing_mismatch")
    request = json.loads(value["request_json"])
    if "refresh_sha256" in request:
        request["refresh_snapshot"] = _context(request["refresh_sha256"])
        if "weights_sha256" in request:
            request["refresh_snapshot"]["weights"] = _context(request["weights_sha256"])
    if "catalog_sha256" in request:
        request["catalog_snapshot"] = _context(request["catalog_sha256"])
    if "eligible_sha256" in request:
        request["eligible_versions"] = _context(request["eligible_sha256"])
    return {**value, "payload": payload, "request": request}


def supersede_unavailable(borrow_id: str, task_id: str, agent_id: str) -> None:
    """Retire an empty failed encoding when its replacement is opened in the same transaction."""
    store = db.borrow_records()
    row = store.borrow(borrow_id)
    if not row or row["closed_at"] is not None or (row["task_id"], row["agent_id"]) != (task_id, agent_id):
        raise ValueError("encoding_recovery_borrow_inactive_or_mismatched")
    receipt = delivery_receipt(borrow_id)
    failure = receipt["payload"].get("availability", {})
    if (
        failure.get("stage") != "situation_encoding"
        or failure.get("reason") != "protocol_failure"
        or receipt["request"]["refresh_snapshot"]["versions"]
        or receipt["payload"]["artifacts"]
    ):
        raise ValueError("encoding_recovery_requires_unavailable_borrow")
    store.retire_unavailable(borrow_id, db.now())


def current_delivery(borrow_id: str) -> dict:
    """The active instruction set is the last verified revision, or the original."""
    revisions = delivery_history(borrow_id)
    return revisions[-1]["payload"] if revisions else delivery_receipt(borrow_id)["payload"]


def execution_artifacts(borrow_id: str, *, facts: dict | None = None) -> list[dict]:
    """Restore only the current, still applicable delivery in a stable snapshot."""
    with db.document_read():
        return _execution_artifacts(borrow_id, facts=facts)


def _execution_artifacts(borrow_id: str, *, facts: dict | None) -> list[dict]:
    from . import long_experience
    from .trajectory import _dependencies

    lease = db.borrow_records().borrow(borrow_id)
    now = db.now()
    if not lease or lease["closed_at"] is not None or lease["expires_at"] <= now:
        raise ValueError("borrow_no_longer_valid")
    agent = db.borrow_records().agent_environment(lease["agent_id"])
    if not agent:
        raise ValueError("borrow_agent_missing")
    artifacts = current_delivery(borrow_id)["artifacts"]
    refs = {(item["id"], item["version"]) for item in artifacts}
    for item in artifacts:
        current = memory.memory_reads.revalidate_material(item["id"], agent["env"], now, facts)
        if item.get("source_section") != long_experience.section_reference(item["id"]):
            raise ValueError("borrowed_section_changed_or_unavailable")
        for dependency in _dependencies(item):
            if (dependency["artifact_id"], dependency["version"]) not in refs:
                from .beacon import evaluate_condition

                if "satisfied_by" not in dependency or evaluate_condition(dependency["satisfied_by"], facts or {})["state"] != "true":
                    raise ValueError("borrowed_dependency_unavailable")
        if item.get("experience") and current:
            info = long_experience._document(current)
            pointer = long_experience.verified_pointer(item)
            if (
                info["sha256"] != pointer["sha256"]
                or info["section_index_sha256"] != pointer["section_index_sha256"]
                or info["chars"] != pointer["chars"]
                or not 0 <= pointer["preview_start"] <= pointer["preview_end"] <= info["chars"]
            ):
                raise ValueError("borrowed_source_changed_or_unavailable")
            if long_experience.digest(current.get("preconditions", "")) != item["experience"]["conditions_sha256"]:
                raise ValueError("borrowed_source_changed_or_unavailable")
            current = {
                **current,
                "body": current["body"][pointer["preview_start"] : pointer["preview_end"]],
                "preconditions": current.get("preconditions", "") if pointer["conditions_complete"] else current.get("preconditions", "")[:1200],
            }
        if not current or any(current.get(key) != item[key] for key in ("id", "version", "kind", "title", "body", "preconditions")):
            raise ValueError("borrowed_source_changed_or_unavailable")
        if item.get("content_sha256"):
            from . import practice

            if practice.content_hash(current) != item["content_sha256"]:
                raise ValueError("borrowed_contract_changed_or_unavailable")
    return artifacts


def delivery_history(borrow_id: str) -> list[dict]:
    """Immutable original + hash-chained refresh receipts; no receipt rewrite."""
    from . import practice

    original = delivery_receipt(borrow_id)
    history: list[dict] = []
    previous = original["payload_sha256"]
    for row in db.borrow_records().delivery_revisions(borrow_id):
        value = json.loads(row["detail"])
        receipt = value["receipt"]
        if (
            value.get("sha256") != practice.digest(receipt)
            or receipt["previous_sha256"] != previous
            or receipt["revision"] != len(history) + 1
            or receipt["payload"]["borrow_id"] != borrow_id
        ):
            raise ValueError("borrow_revision_chain_invalid")
        history.append({**receipt, "sha256": value["sha256"]})
        previous = value["sha256"]
    return history


def application_delivery(borrow_id: str) -> dict:
    """Union for attribution only; active instructions are the latest revision.

    Keeping all exact delivered versions permits feedback about an earlier
    application after its observation lease expires. It does not imply that
    every historical artifact remains currently applicable.
    """
    from . import practice

    initial = delivery_receipt(borrow_id)["payload"]
    history = delivery_history(borrow_id)
    cards = {a["id"]: a for a in initial["artifacts"]}
    for revision in history:
        for card in revision["payload"]["artifacts"]:
            if card["id"] in cards and practice.content_hash(cards[card["id"]]) != practice.content_hash(card):
                raise ValueError("borrow_revision_version_conflict")
            cards[card["id"]] = card
    return {
        **initial,
        "artifacts": list(cards.values()),
        "delivery_revisions": history,
        "latest_situation": history[-1]["situation"] if history else delivery_receipt(borrow_id)["request"].get("situation"),
    }


def refresh_delivery(borrow_id: str, *, situation: dict, operation_id: str, observation_receipt: dict, query: str | None = None) -> dict:
    """Pure selection and telemetry only, for the current borrow.

    Facts must already be verified by the trusted caller's observation adapter.
    No model, learning, native action, or new version is invoked here.
    """
    from . import beacon, beacon_slice, practice

    if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 200:
        raise ValueError("invalid_refresh_operation_id")
    normalized = beacon.normalize_situation(situation)
    with db.atomic():
        original = delivery_receipt(borrow_id)
        request = original["request"]
        if request.get("practice_protocol") != practice.PROTOCOL or "refresh_snapshot" not in request:
            raise ValueError("refresh_requires_addressed_snapshot")
        borrow = db.borrow_records().borrow(borrow_id)
        if not borrow or borrow["closed_at"] is not None or borrow["expires_at"] <= db.now():
            raise ValueError("refresh_requires_open_borrow")
        history = delivery_history(borrow_id)
        arguments: dict[str, object] = {"situation": normalized, "observation_receipt": observation_receipt}
        if query is not None:
            arguments["query"] = query
        for previous in history:
            if previous["operation_id"] == operation_id:
                if previous["arguments_sha256"] != practice.digest(arguments):
                    raise ValueError("refresh_replay_changed")
                return previous
        snapshot = request["refresh_snapshot"]
        live = db.memory_rows().graph_artifacts()
        section_ids = db.memory_rows().section_ids()
        for aid, expected in snapshot["hashes"].items():
            row = live.get(aid)
            if not row or practice.content_hash(row) != expected:
                raise ValueError("refresh_source_snapshot_changed")
            from . import long_experience

            if (long_experience.section_reference(aid) if aid in section_ids else None) != snapshot.get("source_sections", {}).get(aid):
                raise ValueError("refresh_source_section_changed")
        agent = db.borrow_records().agent_environment(borrow["agent_id"])
        trace: dict = {}
        arts = beacon_slice.slice_for(
            request["class_key"],
            situation=normalized,
            trace=trace,
            budget=request["budget"],
            kinds=request["kinds"],
            query=request["query"] if query is None else query,
            agent_env=agent["env"] if agent else "",
            agent_id=borrow["agent_id"],
            eligible_versions=snapshot["versions"],
            query_enabled=request["query_enabled"],
            weight_snapshot=snapshot["weights"],
            ranking_snapshot=snapshot.get("ranking"),
            address_revision=original["payload"]["selection_trace"].get("address_revision", ""),
        )
        cards = []
        for a in arts:
            card = {k: a[k] for k in ("id", "kind", "title", "body", "preconditions", "version", "status", "via")}
            card.update(origin=a.get("origin") or "опыт", weight=round(a["weight"], 3), beacon=json.loads(a.get("beacon_json") or "{}"))
            card["content_sha256"] = practice.content_hash(card)
            if a.get("experience"):
                card["experience"] = a["experience"]
            if a.get("source_section"):
                card["source_section"] = a["source_section"]
            if memory.injection_flags(a["title"] + " " + a["body"]):
                card["warning"] = memory.INJECTION_WARNING
            if a["kind"] in ("skill", "tool"):
                newer = db.borrow_records().successor(a["id"])
                card["contract"] = {
                    "version": a["version"],
                    "is_latest": newer is None,
                    "newer_candidate": newer["id"] if newer else None,
                    "scope": json.loads(a.get("pre_json") or "[]"),
                }
            cards.append(card)
        _compact_trace(trace)
        # Guidance is a projection of one selection, not an incremental update.
        # A resolved choice must not inherit missing actions or coverage from
        # the initial delivery. Keep its immutable receipt and envelope intact.
        initial = original["payload"]
        initial_guidance = _visible_guidance(initial["selection_trace"], borrow_id, 0)
        payload = {
            **{key: value for key, value in initial.items() if key not in initial_guidance},
            **_visible_guidance(trace, borrow_id, len(history) + 1),
            "artifacts": cards,
            "selection_trace": trace,
            "revision": len(history) + 1,
            "active_revision_replaces_previous": True,
        }
        receipt = {
            "schema": "era-borrow-revision-v1",
            "revision": len(history) + 1,
            "previous_sha256": history[-1]["sha256"] if history else original["payload_sha256"],
            "operation_id": operation_id,
            "arguments_sha256": practice.digest(arguments),
            "observation_receipt": observation_receipt,
            "situation": normalized,
            "payload": payload,
            "learning_applied": False,
        }
        sha = practice.digest(receipt)
        db.log("заимствование.ревизия", borrow_id, {"receipt": receipt, "sha256": sha})
        from . import trajectory

        # Individual facts have their own leases; the plan lives for the borrow.
        trajectory.open_plan(borrow_id, payload, expires_at=borrow["expires_at"], revision_id=sha)
        proofs = normalized["fact_evidence"]
        if any(normalized["facts"].get(k) is not None for k in proofs):
            bound = {**normalized, "facts": {k: normalized["facts"][k] for k in proofs}}
            witness = observation_receipt
            if not isinstance(witness, dict) or set(witness) != {"event_id", "sha256", "namespace"}:
                witness = {"namespace": "borrow-revision", "event_id": operation_id, "sha256": sha}
            trajectory.observe_facts(borrow_id, bound, witness)
        if any(value is None for value in normalized["facts"].values()):
            trajectory.invalidate_facts(borrow_id, normalized, sha)
        return {**receipt, "sha256": sha}


def close_borrow(
    borrow_id: str,
    outcome: str,
    applied_ids: list[str],
    mismatch: str = "",
    exec_steps: int = 0,
    exec_tokens: int = 0,
    exec_cost: float = 0.0,
    agent_id: str = "",
    learn: bool = True,
    application_reports: list[dict] | None = None,
    protocol: str | None = None,
) -> dict:
    """Close the owned borrow and record all permitted learning effects in the same transaction.

    With learning disabled, only the outcome and execution telemetry are saved.
    A successful retry returns the recorded outcome without applying the effects again.
    """
    if outcome not in ("успех", "неудача"):
        raise ValueError("outcome must be 'успех' or 'неудача'")
    with db.atomic():
        store = db.borrow_records()
        from . import practice

        signature = practice.digest(
            dict(
                outcome=outcome,
                applied=sorted(applied_ids),
                mismatch=mismatch,
                steps=exec_steps,
                tokens=exec_tokens,
                cost=float(exec_cost),
                learn=learn,
                reports=sorted(application_reports or [], key=practice.digest),
            )
        )
        b = store.lock_closure(borrow_id)
        if not b:
            raise ValueError(f"Borrow not found: {borrow_id}")
        if agent_id and b["agent_id"] != agent_id:
            raise PermissionError(f"Borrow {borrow_id} belongs to {b['agent_id']}. Closing it as {agent_id} was denied")
        if protocol is not None and (protocol not in ("legacy", "addressed-v1") or protocol != b["practice_protocol"]):
            raise ValueError("closure_practice_protocol_mismatch")
        if b["closed_at"]:
            event = store.closure_detail(borrow_id)
            expected = json.loads(event[0]).get("closure_sha256") if event else None
            if expected:
                if expected != signature:
                    raise ValueError("closure_replay_payload_conflict")
                return {"borrow_id": borrow_id, "already_closed": True, "outcome": b["outcome"]}
            if (
                b["outcome"] != outcome
                or b["mismatch"] != mismatch
                or (b["practice_protocol"] == "addressed-v1" and application_reports is None and store.application_digests(borrow_id))
            ):
                raise ValueError("legacy_closure_replay_conflict")
            if b["practice_protocol"] == "addressed-v1" and application_reports is not None:
                from . import practice

                # Exact replay validation happens before the already-closed answer.
                existing = {r["artifact_id"]: r["report_sha256"] for r in store.application_digests(borrow_id)}
                if existing != {r["artifact_id"]: practice.digest(r) for r in application_reports}:
                    raise ValueError("addressed closure replay payload conflict")
            return {"borrow_id": borrow_id, "already_closed": True, "outcome": b["outcome"]}
        from ..models import llm

        learn = llm.strict_bool(learn, "learn") and bool(b["learning_allowed"]) and not operations.held_out()
        if b["task_id"]:
            task = store.task_learning(b["task_id"])
            learn = learn and bool(task and task["learning_allowed"])
            store.restrict_task_learning(int(learn), b["task_id"])
        listed = {x["id"] for x in json.loads(b["artifact_ids"])}
        if b["practice_protocol"] == "addressed-v1":
            listed = {a["id"] for a in application_delivery(borrow_id)["artifacts"]}
        applied = list(dict.fromkeys(a for a in applied_ids if a in listed))
        ok = outcome == "успех"
        promoted: list[str] = []
        addressed = b["practice_protocol"] == "addressed-v1"
        local_result = None
        learning_applied = learn
        if addressed:
            from . import practice

            reports = application_reports or []
            claimed = {r.get("artifact_id") for r in reports if isinstance(r, dict) and r.get("applied") is True}
            if not claimed <= set(applied):
                raise ValueError("addressed application missing from applied_ids")
            local_result = practice.record_reports(b, reports, learn=learn)
            learning_applied = learn and any(r["verification"] == "contract_admitted" for r in local_result["reports"])
            applied = sorted(aid for aid in claimed if aid is not None)
        elif application_reports is not None:
            raise ValueError("addressed reports require addressed borrow")
        if learn and not addressed:
            # Repeated submission of the same outcome must not duplicate applications.
            for aid in applied:
                store.add_application(f"app_{borrow_id}_{aid}", aid, borrow_id, b["agent_id"], outcome, mismatch, db.now(), 0 if ok else 1)
            # Apply the permitted learning effects.
            credited: set[tuple] = set()
            for aid in applied:
                weights.record_application(aid, ok)
                memory.update_outcome_zone(aid)
                if not ok:
                    # Cap negative contributions to author reputation per agent just as positive contributions are capped.
                    failures = store.failed_applications(aid, b["agent_id"])
                    if failures is None:
                        raise RuntimeError("failed_application_count_missing")
                    n_fail = failures[0]
                    if n_fail <= weights.PRACTICE_CAP_PER_AGENT:
                        art = memory.artifact_view(aid)
                        if art:
                            weights.update_practice_reputation(art, -0.03, credited)
            # Promotion and co-application links wait for verified success.
        store.close(
            db.now(), outcome, mismatch, json.dumps(applied, ensure_ascii=False), int(exec_steps), int(exec_tokens), float(exec_cost), int(learn), borrow_id
        )
        db.log(
            "заимствование.закрыто",
            borrow_id,
            {"closure_sha256": signature, "исход": outcome, "применено": applied, "промоушены": promoted, "обучение": bool(learn)},
        )
        return {
            "borrow_id": borrow_id,
            "outcome": outcome,
            "applied": applied,
            "promoted": promoted,
            "learning_applied": bool(learning_applied),
            **({"addressed_practice": local_result} if addressed else {}),
            "verification": ("awaiting outcome verification (era_report_work)" if ok else None),
        }


def expire_stale() -> int:
    """Expire open borrows that have exceeded their deadline."""
    with db.atomic():
        store = db.borrow_records()
        expired = store.expire_due(db.now())
        for borrow_id in expired:
            db.log("заимствование.истекло", borrow_id)
        return len(expired)
