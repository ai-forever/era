"""Admitted and still applicable reader-visible facts. Never export the proof ledger."""

from __future__ import annotations

from .recall_advice import _RecallOwner

import json
import time

from ..core import decision_policy, fact_binding, fact_dimensions, fact_scope
from ..experience import beacon, memory_reads
from ..foundation import config
from ..storage import database as db
from . import advice_scope, fact_origins
from .autonomy import digest


def _proofs(network: _RecallOwner, key: str, candidates: dict, trace: dict) -> dict:
    """Intersect owner receipts with current version pins before using any donor journal."""
    proofs: dict[str, dict] = {}
    if not candidates:
        return proofs
    with network.db.receipt_snapshot() as snapshot:
        rows = snapshot.execute(
            """SELECT p.operation,t.body,p.receipt FROM network_publications p
               JOIN tasks t ON t.task_key=p.task
               WHERE t.session_id=? AND t.state='published' AND p.receipt IS NOT NULL AND p.task<>?
               ORDER BY p.operation""",
            (network.sid, key),
        ).fetchall()
        for row in rows:
            if not any(r["id"] in candidates for r in json.loads(row["receipt"]).get("admitted", [])):
                continue
            receipt = network._stored_receipt(snapshot, row["operation"])
            if not receipt or receipt["state"] != "completed" or receipt.get("report_accepted") is not True:
                continue
            donor = json.loads(row["body"])
            report = donor["report"]
            if report["outcome"] != "success":
                for ref in receipt["admitted"]:
                    if ref["id"] in candidates:
                        trace[ref["id"]]["reason"] = "unsuccessful_donor"
                continue
            for ref in receipt["admitted"]:
                card = candidates.get(ref["id"])
                if not card or card["version"] != ref["version"] or card["source_task_id"] != donor["task_id"] or card["author_id"] != donor["agent_id"]:
                    continue
                body = card["body"]
                if body not in report["experience_candidates"] or not fact_binding.binds_journal(body, report["journal"]):
                    continue
                statement, _, span = fact_binding.parts(body)
                if span:
                    quote = report["journal"][slice(*span)]
                    quality = fact_binding.citation_quality(report["journal"], span, statement)
                    if quality != "clipped":
                        check = fact_scope.assess(statement, quote, report["journal"], claim=card["claim"], span=span)
                        trace[card["id"]]["source_scope"] = check.trace()
                        if not check.allowed:
                            trace[card["id"]]["reason"] = check.reason
                            continue
                        proofs[card["id"]] = dict(
                            quote=quote,
                            literal=quality == "literal",
                            qualification=fact_binding.qualification(report["journal"], span),
                            source_check=digest([check.trace(), digest(report["journal"])]),
                        )
        requests = {aid: (candidates[aid]["claim"]["statement"], proof["quote"]) for aid, proof in proofs.items()}
        for aid, origins in fact_origins.project(network, snapshot, requests).items():
            proofs[aid]["origins"] = origins
    return proofs


def _subject(name: str) -> str:
    return fact_binding.norm(name).replace("’", "'")


def _changed_subjects(rows: dict, scope: dict, versions: dict) -> dict[str, list[dict]]:
    """A new peer outside the sealed borrow can invalidate an answer, never join it."""
    changed: dict[str, list[dict]] = {}
    for aid, row in rows.items():
        if (
            row["version"] == versions.get(aid)
            or aid in scope["denied"]
            or row["retired"]
            or row["status"] not in config.READABLE_ARTIFACT_STATUSES
            or row["env"] != scope["env"]
            or (row["class_key"] != scope["request"]["class_key"] and row["class_key"] != scope.get("shared_fact_donor"))
            or not row["body"].startswith("Type: fact\n")
        ):
            continue
        try:
            claim = fact_binding.bound(row, beacon.validate_metadata(json.loads(row["beacon_json"])))
            changed.setdefault(_subject(claim["subject"]), []).append(claim)
        except (TypeError, ValueError, PermissionError, KeyError):
            continue
    return changed


def _comparison(card: dict, scope: dict, meta: dict, claim: dict, statement: str) -> bool:
    """Only a less constrained report of the very same assertion may inform an owner inquiry."""
    if (
        not decision_policy.is_strict()
        or not statement.strip()
        or not scope["constraints"]
        or meta["address"]["constraints"]
        or meta["pre"]
        or json.loads(card["pre_json"])
        or scope.get("sources")
        or scope.get("conflicts")
        or "catalog_snapshot" in scope["request"]
        or not fact_binding.contains(claim["subject"], statement)
    ):
        return False
    # Keep both sides of the value slot intact, including modifiers of the subject.
    before, value, after = fact_binding.norm(claim["statement"]).partition(fact_binding.norm(claim["value"]))
    incoming = fact_binding.norm(statement)
    if not value or not fact_binding.contains(claim["subject"], before + " " + after):
        return False
    if not incoming.startswith(before) or not incoming.endswith(after) or not incoming[len(before) : len(incoming) - len(after)].strip():
        return False
    # Re-run all other applicability checks, without extending this borrow
    # or letting the statement itself establish a prerequisite.
    return advice_scope.applicable(card, dict(scope, constraints=[]))


def collect(network: _RecallOwner, key: str, task: dict, bid: str, *, statement: str = "", compare: bool = False) -> tuple[list[dict], dict]:
    """The snapshot is only a ceiling. Recheck status, time, provenance, scope and original prerequisites."""
    authorized: dict[str, dict] = {}
    trace: dict[str, dict] = {}
    with db.document_read():
        lease = db.network_owner_records().active_lease(bid)
        if not lease or lease["closed_at"] is not None or lease["expires_at"] <= time.time() or lease["agent_id"] != task["agent_id"]:
            return [], trace
        try:
            scope = advice_scope.live_scope(task, bid, lease["env"], None, namespace=network.namespace, sid=network.sid)
        except (ValueError, TypeError, KeyError, PermissionError):
            return [], trace
        if not scope or scope["sources"] or scope["conflicts"] or any(k.lower().startswith("source.") for k in scope["facts"]):
            return [], trace
        from .fact_sharing import permitted_donor

        donor = permitted_donor(network.namespace, key, scope["request"]["class_key"])
        if donor:
            scope = dict(scope, shared_fact_donor=donor)
        snapshot = scope["request"]["refresh_snapshot"]
        rows = db.memory_rows().graph_artifacts()
        changed = _changed_subjects(rows, scope, snapshot["versions"])
        for aid, version in snapshot["versions"].items():
            row = rows.get(aid)
            if not row or not row["body"].startswith("Type: fact\n"):
                continue
            trace[aid] = dict(version=version, reason="unavailable")
            if row["version"] != version or row.get("warning"):
                continue
            try:
                card = memory_reads.revalidate_material(aid, lease["env"], db.now(), scope["facts"])
                trace[aid]["reason"] = "outside_scope_or_preconditions"
                matched = advice_scope.applicable(card, scope, fact_task=task, statement=statement)
                if not matched and not compare:
                    continue
                trace[aid]["reason"] = "unbound"
                meta = beacon.validate_metadata(json.loads(card["beacon_json"]))
                claim = fact_binding.bound(card, meta)
                if not matched and not _comparison(card, scope, meta, claim, statement):
                    trace[aid]["reason"] = "outside_scope_or_preconditions"
                    continue
                if any(not fact_dimensions.different_property(claim, peer) for peer in changed.get(_subject(claim["subject"]), [])):
                    trace[aid]["reason"] = "subject_changed"
                    continue
                trace[aid]["reason"] = "missing_evidence"
                authorized[aid] = dict(card, claim=claim, has_requirements=bool(meta["pre"] or meta["address"]["constraints"] or json.loads(card["pre_json"])))
                if not matched:
                    authorized[aid]["comparison_only"] = True
                elif (
                    donor
                    and not compare
                    and not statement
                    and not changed
                    and card["class_key"] == donor
                    and not scope["constraints"]
                    and not scope["facts"]
                    and not authorized[aid]["has_requirements"]
                ):
                    # Owner-only, never taken from the client's input. Does not
                    # enlarge the snapshot, waive provenance or establish trust.
                    authorized[aid]["shared_observation"] = True
            except (TypeError, ValueError, PermissionError, KeyError):
                continue
    proofs = _proofs(network, key, authorized, trace)
    result = []
    from .fact_pending import dependencies

    required = dependencies(network) if proofs else set()

    for aid, proof in proofs.items():
        card = authorized[aid]
        if not proof["origins"] and (card["source_task_id"], digest(card["claim"]["statement"])) in required:
            trace[aid]["reason"] = "owner_origin_unavailable"
            continue
        trace[aid]["reason"] = "eligible"
        result.append(dict(card, **proof))
    return sorted(result, key=lambda c: c["id"]), trace


def pins(cards: list[dict], subject: str = "") -> str:
    """Keep the original ceiling. A scoped delivery depends on every plausible version of its subject."""
    data = []
    for c in cards:
        other = _subject(c["claim"]["subject"])
        if subject and not (fact_binding.contains(_subject(subject), other) or fact_binding.contains(other, _subject(subject))):
            continue
        pin = [c["id"], c["version"], c["claim"], c["has_requirements"], c["literal"], *c.get("origins", [])]
        if c.get("shared_observation"):
            pin.append("shared-observation-v1")
        if c.get("qualification"):
            pin.append(digest(c["qualification"]))
        if c.get("source_check"):
            pin.append(c["source_check"])
        data.append(pin)
    return digest(data)
