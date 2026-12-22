"""Reconcile the legacy admission ledger without rewriting votes or choosing a winner."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
import hashlib
import json
from typing import Any

from ..foundation.runtime_io import canonical

Read = Callable[[str], Iterable[Any]]


def _relations(aid: str, version: int, votes: list[dict], stored: list[dict], rows: dict[str, tuple]) -> bool:
    """Reconstruct version-bound proposals, their evidence and the recorded receipt."""
    groups: dict[str, dict] = defaultdict(dict)
    for vote in votes:
        for item in vote.get("relations", []):
            proposal = canonical({name: item[name] for name in ("target_id", "target_version", "relation", "scope")})
            groups[proposal][vote["judge"]] = item["evidence"]
    expected = {}
    for raw, evidence in groups.items():
        proposal = json.loads(raw)
        rid = "rel_" + hashlib.sha256(canonical([aid, version, proposal]).encode()).hexdigest()[:32]
        state = "accepted" if len(evidence) >= 2 else "proposed"
        target, kind = proposal["target_id"], proposal["relation"]
        row = rows.get(rid)
        if not row or row[:5] != (version, target, proposal["target_version"], kind, state):
            return False
        if json.loads(row[5]) != proposal["scope"] or json.loads(row[6]) != evidence:
            return False
        expected[rid] = {"id": rid, "state": state, "relation": kind, "target_id": target, "supporting_judges": sorted(evidence)}
    return len(stored) == len(expected) and set(rows) == set(expected) and {r["id"]: r for r in stored} == expected


def _reviewed_edges(aid: str, event: dict, artifacts: dict[str, tuple], edges: dict[str, tuple]) -> set[str]:
    """Reconstruct inherited restrictions in either direction from independent reviews."""
    receipts = event.get("version_review", [])
    if not isinstance(receipts, list) or (receipts and not event["голоса_за"]):
        raise ValueError
    if event.get("decision_mode") == "strict" and event["статус"] == "отклонён":
        if receipts:
            raise ValueError
        return set()
    if not event["голоса_за"]:
        return set()
    decisions = {r["id"]: r for r in receipts}
    if len(decisions) != len(receipts):
        raise ValueError
    groups: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(dict))
    for vote in event["вердикты"]:
        entries = vote.get("version_review", [])
        if not isinstance(entries, list) or len(entries) != len(decisions) or {e["id"] for e in entries} != set(decisions):
            raise ValueError
        for item in entries:
            groups[item["id"]][canonical([item["decision"], item["scope"]])][vote["judge"]] = item
    claimed: set[str] = set()
    predecessor = artifacts[aid][5]
    for rid, receipt in decisions.items():
        src, sv, dst, dv, kind, state, scope, _ = edges[rid]
        outgoing = src == predecessor
        peer = dst if outgoing else src
        if state != "accepted" or kind == "alternative" or predecessor not in (src, dst) or artifacts[src][0] != sv or artifacts[dst][0] != dv or peer == aid:
            raise ValueError
        action, conditions = receipt["decision"], receipt["scope"]
        if action not in ("keep", "end", "revise") or not isinstance(conditions, list):
            raise ValueError
        if action != "revise" and canonical(conditions) != canonical(sorted(json.loads(scope), key=canonical)):
            raise ValueError
        matching = groups[rid][canonical([action, conditions])]
        if len(matching) < 2 or receipt["judges"] != sorted(matching):
            raise ValueError
        evidence = {}
        for judge, item in matching.items():
            if not all(isinstance(item[k], str) and item[k].strip() for k in ("candidate_quote", "peer_quote", "reason")):
                raise ValueError
            if item["candidate_quote"] not in artifacts[aid][6] or item["peer_quote"] not in artifacts[peer][6]:
                raise ValueError
            evidence[judge] = {
                "candidate_quote": item["candidate_quote" if outgoing else "peer_quote"],
                "target_quote": item["peer_quote" if outgoing else "candidate_quote"],
                "reason": item["reason"],
            }
        if action == "end":
            if "replacement" in receipt:
                raise ValueError
            continue
        new_src = (aid, artifacts[aid][0]) if outgoing else (src, sv)
        new_dst = (dst, dv) if outgoing else (aid, artifacts[aid][0])
        key = "inherit_" + hashlib.sha256(canonical([rid, new_src, new_dst, conditions]).encode()).hexdigest()[:32]
        row = edges[key]
        if receipt["replacement"] != key or row[:6] != (*new_src, *new_dst, kind, "accepted"):
            raise ValueError
        if canonical(json.loads(row[6])) != canonical(conditions) or canonical(json.loads(row[7])) != canonical(evidence):
            raise ValueError
        claimed.add(key)
    return claimed


def _report_evidence(read: Read, artifacts: dict[str, tuple]) -> tuple[dict[str, dict], dict[str, str], set[str]]:
    """Keep only transitions witnessed by the report bound to this exact candidate."""
    pending: dict[str, dict] = {}
    held_sections: dict[str, str] = {}
    direct: set[str] = set()
    for key, state, data in read("SELECT logical_key,state,data FROM operations WHERE kind='report'"):
        report = json.loads(data)
        settled = report.get("publication_settled") is True
        for item in report.get("candidates", []):
            ids = item.get("addressed_artifact_ids") or [item.get("artifact_id")]
            panels = item.get("addressed_panel_results") or list(item.get("addressed_applied_panels", {}).values()) or [item.get("panel")]
            for panel in panels:
                if not panel:
                    continue
                aid = panel["artifact_id"]
                if aid not in ids or aid not in artifacts or key != "report:" + str(artifacts[aid][4]):
                    continue
                if settled and panel.get("novelty") == "new":
                    if (
                        panel.get("panel_called") is not False
                        or "votes_accept" in panel
                        or "verdicts" in panel
                        or panel.get("status") != "верифицированный"
                        or panel.get("reason") != "no_related_version"
                        or aid in direct
                    ):
                        raise ValueError("invalid_direct_admission")
                    direct.add(aid)
                if not settled and state in ("pending", "failed", "interrupted", "unknown"):
                    pending[aid] = panel
                if (
                    (settled or aid in pending)
                    and item.get("addressed_published") is True
                    and panel.get("section_ready") is False
                    and panel["status"] in ("новый", "отклонён")
                ):
                    held_sections[aid] = panel["status"]
    return pending, held_sections, direct


def _verdict(aid: str, version: int, status: str, event: dict, votes: list[tuple], relations: dict[str, tuple]) -> str:
    """Check all judges and allow later promotion or quarantine without inventing a vote."""
    recorded = event["вердикты"]
    expected = [(vote["judge"], vote["verdict"], vote["model"], vote["reason"]) for vote in recorded]
    if len(votes) != 3 or {v[0] for v in votes} != {"strict", "context", "practical"} or sorted(expected) != sorted(votes):
        return "votes"
    yes = sum(v[1] == "принять" for v in votes)
    mode = event.get("decision_mode", "soft")
    if mode not in ("soft", "strict") or any(v.get("decision_mode", "soft") != mode for v in recorded):
        return "policy"
    if mode == "strict" and any(v[1] not in ("принять", "отклонить") or not isinstance(v[3], str) or not v[3].strip() for v in votes):
        return "votes"
    result = "верифицированный" if yes >= 2 else "меньшинство" if mode == "soft" and yes == 1 else "отклонён"
    if event["голоса_за"] != yes or event["статус"] != result:
        return "outcome"
    if status not in {result, "карантин"} and not (yes >= 2 and status in {"апробированный", "канон"}):
        return "status"
    publishing = [] if mode == "strict" and result == "отклонён" else recorded
    if not _relations(aid, version, publishing, event.get("relations", []), relations):
        return "relations"
    return ""


def panel_discrepancies(read: Read) -> dict[str, list[str]]:
    """List conflicting versions. Legacy individual credits have no traceable event."""
    issues: dict[str, list[str]] = defaultdict(list)
    votes: dict[str, list[tuple]] = defaultdict(list)
    decisions: dict[str, list[str]] = defaultdict(list)
    relations: dict[str, dict[str, tuple]] = defaultdict(dict)
    for aid, *vote in read("SELECT artifact_id,judge,verdict,model,reason FROM judgments"):
        votes[aid].append(tuple(vote))
    seqs = {}
    for aid, detail, seq in read("SELECT ref,detail,seq FROM events WHERE kind='панель.вердикт'"):
        decisions[aid].append(detail)
        seqs[aid] = seq
    revoked: set[str] = set()
    rejected: set[str] = set()
    for aid, kind, seq, detail in read("SELECT ref,kind,seq,detail FROM events WHERE kind IN ('артефакт.отозван','документ.допуск_отклонён')"):
        if seq <= seqs.get(aid, 0):
            continue
        try:
            proof = json.loads(detail)
            if kind == "артефакт.отозван" and isinstance(proof.get("причина"), str) and "агентов_на_пересборку" in proof:
                revoked.add(aid)
            elif kind == "документ.допуск_отклонён" and (proof.get("all_parts_accepted") is False or proof.get("consistency_accepted") is False):
                rejected.add(aid)
        except (ValueError, TypeError, AttributeError):
            issues[aid].append("malformed_transition")
    edges: dict[str, tuple] = {}
    unclaimed: set[str] = set()
    for aid, rid, *relation in read("SELECT src,id,src_version,dst,dst_version,relation,state,scope_json,evidence_json FROM artifact_relations"):
        edges[rid] = (aid, *relation)
        if not rid.startswith("inherit_"):
            relations[aid][rid] = tuple(relation)
        else:
            unclaimed.add(rid)
    artifacts = {row[0]: tuple(row)[1:] for row in read("SELECT id,version,status,author_id,class_key,source_task_id,supersedes,body,retired FROM artifacts")}
    try:
        pending, sections, direct = _report_evidence(read, artifacts)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("legacy_report_evidence_requires_review") from exc
    credits: Counter[tuple] = Counter()
    members: dict[tuple, set[str]] = defaultdict(set)
    credited: set[str] = set()
    outcomes: dict[str, str] = dict(sections)
    # A directly admitted first contribution needs its own immutable report
    # and content evidence. Never synthesize three votes for reconciliation.
    for aid, detail in read("SELECT ref,detail FROM events WHERE kind='опыт.новый'"):
        try:
            version, status, _, _, task, predecessor, body, retired = artifacts[aid]
            event = json.loads(detail)
            event.pop("клиент", None)
            expected = {
                "version": 1,
                "source_task_id": task,
                "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
                "status": "верифицированный",
                "novelty": "new",
                "panel_called": False,
                "reason": "no_related_version",
            }
            if (
                aid not in direct
                or aid in decisions
                or aid in votes
                or aid in relations
                or version != 1
                or predecessor
                or not task
                or canonical(event) != canonical(expected)
                or not (status in {"верифицированный", "апробированный", "канон", "карантин"} or status == "отозван" and retired and aid in revoked)
            ):
                raise ValueError
            outcomes[aid] = "верифицированный"
            direct.remove(aid)
        except (ValueError, KeyError, TypeError, AttributeError):
            issues[aid].append("direct_admission_inconsistent")
    for aid in sorted(direct):
        issues[aid].append("direct_admission_missing")
    for aid in sorted(set(votes) | set(decisions) | set(relations)):
        if aid not in artifacts or len(decisions[aid]) != 1:
            issues[aid].append("receipt_count" if aid in artifacts else "artifact_missing")
            continue
        version, status = artifacts[aid][:2]
        try:
            event = json.loads(decisions[aid][0])
            original = event["статус"]
            published = sections.get(aid, "отклонён" if aid in rejected else original)
            if aid in revoked:
                if status != "отозван" or artifacts[aid][7] != 1:
                    issues[aid].append("revocation")
                status = original
            elif aid in pending:
                if status != "новый" or pending[aid].get("verdicts") != event["вердикты"] or pending[aid].get("status") != published:
                    issues[aid].append("pending_publication")
                status = original
            elif aid in rejected or aid in sections:
                if status != published:
                    issues[aid].append("document_status")
                status = original
            mismatch = _verdict(aid, version, status, event, votes[aid], relations[aid])
            if mismatch:
                issues[aid].append(mismatch)
            outcomes[aid] = published
            if "publication_delta" in event:
                delta = event["publication_delta"]
                allowed = {0.0, -0.05} if original == "отклонён" else {0.0, 0.01, 0.03} if original == "верифицированный" else {0.0}
                if type(delta) not in (int, float) or delta not in allowed:
                    issues[aid].append("credit_delta")
                elif delta:
                    owner = (artifacts[aid][2], artifacts[aid][3].split(".")[0])
                    credits[owner] += 1
                    members[owner].add(aid)
                    credited.add(aid)
            try:
                claims = _reviewed_edges(aid, event, artifacts, edges)
                if not claims <= unclaimed:
                    raise ValueError
                unclaimed.difference_update(claims)
            except (ValueError, KeyError, TypeError, AttributeError):
                issues[aid].append("version_review")
        except (ValueError, KeyError, TypeError, AttributeError):
            issues[aid].append("malformed_receipt")

    for key in sorted(unclaimed):
        issues[edges[key][0]].append("unverified_inherited_relation")
    for task, raw in read("SELECT ref,detail FROM events WHERE kind='панель.репутация_отчёта'"):
        try:
            event = json.loads(raw)
            owner = (event["author_id"], event["topic"])
            ids = event["artifact_ids"]
            if not isinstance(ids, list) or not ids or not all(isinstance(a, str) for a in ids):
                raise ValueError
            for aid in ids:
                _, _, author, key, source = artifacts[aid][:5]
                if aid in credited or aid in pending or (author, key.split(".")[0]) != owner or source != task:
                    issues[aid].append("credit_identity")
                credited.add(aid)
            statuses = {outcomes[aid] for aid in ids}
            allowed = {-0.05} if "отклонён" in statuses else {0.01, 0.03} if "верифицированный" in statuses else {0.0}
            if type(event["delta"]) not in (int, float) or event["delta"] not in allowed:
                issues[ids[0]].append("credit_delta")
            if event["delta"]:
                credits[owner] += 1
                members[owner].update(ids)
        except (ValueError, KeyError, TypeError, AttributeError):
            issues[task].append("credit_unverifiable")
    counts = {(author, topic): n for author, topic, n in read("SELECT author_id,topic,n_events FROM reputation")}
    for owner, n in credits.items():
        if counts.get(owner, 0) < n:
            for aid in sorted(members[owner]):
                issues[aid].append("credit_missing")
    return dict(issues)


def require_consistent_panels(read: Read) -> None:
    """Block the legacy profile pending explicit review rather than suppressing duplicates."""
    conflicts = panel_discrepancies(read)
    if conflicts:
        raise ValueError("legacy_panel_reconciliation_required:" + canonical(conflicts))
