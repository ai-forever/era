"""Pure admission rules for partial documents; no model call or DB side effect."""

from __future__ import annotations

from collections.abc import Set
import hashlib
import json


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def global_receipt(value: dict, *, source_sha256: str, parts: list[dict], raw: str) -> dict:
    """Accept only a complete, source-bound global review, including the tail."""
    keys = {"verdict", "reason", "source_sha256", "covered_parts", "global_required_parts", "blocked_parts", "global_obligations"}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("global_review_exact_fields_required")
    count = len(parts)
    coverage = value["covered_parts"]
    if (
        value["source_sha256"] != source_sha256
        or not isinstance(coverage, list)
        or any(type(index) is not int for index in coverage)
        or coverage != list(range(count))
    ):
        raise ValueError("global_review_incomplete_source_coverage")
    if value["verdict"] not in ("принять", "отклонить") or not isinstance(value["reason"], str):
        raise ValueError("global_review_invalid_verdict")
    for key in ("global_required_parts", "blocked_parts"):
        indexes = value[key]
        if not isinstance(indexes, list) or any(type(i) is not int or not 0 <= i < count for i in indexes) or indexes != sorted(set(indexes)):
            raise ValueError("global_review_invalid_part_references")
    obligations = value["global_obligations"]
    if not isinstance(obligations, list) or len(obligations) > 1024:
        raise ValueError("global_review_invalid_obligations")
    seen = set()
    for item in obligations:
        if (
            not isinstance(item, dict)
            or set(item) != {"id", "text", "source_part", "quote"}
            or not all(isinstance(item[k], str) and item[k].strip() for k in ("id", "text", "quote"))
            or type(item["source_part"]) is not int
            or not 0 <= item["source_part"] < count
            or item["id"] in seen
        ):
            raise ValueError("global_review_invalid_obligation")
        seen.add(item["id"])
        part = parts[item["source_part"]]
        if item["quote"] not in raw[part["start"] : part["end"]]:
            raise ValueError("global_review_unbound_obligation_quote")
    return value


def global_contract(votes: list[dict], parts: list[dict], source_sha256: str) -> dict:
    """Conservative union of independent accepted panels, never majority deletion.

    A dissenting panel cannot silently remove a prohibition: any explicit
    global rejection leaves the global contract pending for adjudication.
    Independent local section rejection may coexist with a verified contract.
    """
    accepted = [v for v in votes if v["verdict"] == "принять"]
    complete = len(votes) == 3 and len({v["judge"] for v in votes}) == 3
    verified = complete and len(accepted) >= 2 and all(v["verdict"] != "отклонить" for v in votes)
    required: set[int] = set()
    blocked: set[int] = set()
    obligations: dict[str, dict] = {}
    definitions: dict[str, dict] = {}
    for vote in accepted:
        required.update(vote["global_required_parts"])
        blocked.update(vote["blocked_parts"])
        for item in vote["global_obligations"]:
            key = item["id"]
            if key in definitions and definitions[key] != item:
                verified = False
            definitions[key] = item
            obligations[_hash(item)] = item
    value = {
        "schema": "global-contract-v2",
        "source_sha256": source_sha256,
        "covered_parts": list(range(len(parts))) if complete else [],
        "status": "verified" if verified else "pending",
        "required_parts": sorted(required),
        "blocked_parts": sorted(blocked),
        "obligations": [obligations[k] for k in sorted(obligations)],
        "review_policy": "all-parts-covered-no-unresolved-global-dissent-v2",
    }
    return {**value, "sha256": _hash(value)}


def direct_contract(parts: list[dict], source_sha256: str) -> dict:
    """Keep the union of all FA-encoded, source-bound obligations without inventing votes."""
    obligations = [{**entry, "id": f"{i}:{entry['id']}", "source_part": i} for i, part in enumerate(parts) for entry in part["metadata"]["obligations"]]
    value = {
        "schema": "global-contract-v2",
        "source_sha256": source_sha256,
        "covered_parts": list(range(len(parts))),
        "status": "verified",
        "required_parts": [],
        "blocked_parts": [],
        "obligations": obligations,
        "review_policy": "new-complete-source-obligations-v1",
    }
    return {**value, "sha256": _hash(value)}


def validate_contract(contract: dict, source_sha256: str, count: int) -> None:
    """Check that the global document contract binds the given source digest and section count."""
    content = {k: v for k, v in contract.items() if k != "sha256"}
    definitions: dict[str, dict] = {}
    for item in contract.get("obligations", []):
        if contract.get("status") == "verified" and item["id"] in definitions and definitions[item["id"]] != item:
            raise ValueError("conflicting_global_obligations")
        definitions[item["id"]] = item
    coverage = contract.get("covered_parts")
    if (
        contract.get("schema") != "global-contract-v2"
        or contract.get("source_sha256") != source_sha256
        or not isinstance(coverage, list)
        or any(type(index) is not int for index in coverage)
        or coverage != list(range(count))
        or contract.get("sha256") != _hash(content)
    ):
        raise ValueError("global_contract_revision_or_coverage_changed")


def dependencies(parts: list[dict], contract: dict, index: int) -> list[int]:
    """Return the required predecessor section indexes under section and global obligations."""
    return sorted((set(parts[index]["metadata"]["required_parts"]) | set(contract.get("required_parts", []))) - {index})


def readiness(parts: list[dict], contract: dict, corpus_passed: Set[int]) -> tuple[set[int], dict[int, str]]:
    """Return sections whose required predecessors can be executed in order.

    A rejected/unchecked tail blocks dependent sections, not unrelated ones.
    A global contradiction, incomplete coverage or missing global section
    blocks all. Removing candidates to a fixed point handles transitive deps.
    """
    if contract["status"] != "verified":
        return set(), {i: "global_contract_pending" for i in range(len(parts))}
    allowed, reasons = set(), {}
    for i, part in enumerate(parts):
        if i in contract["blocked_parts"]:
            reasons[i] = "global_review_blocks_section"
        elif contract.get("review_policy") != "new-complete-source-obligations-v1" and sum(v["verdict"] == "принять" for v in part["votes"]) < 2:
            reasons[i] = "source_section_rejected"
        elif i not in corpus_passed:
            reasons[i] = "corpus_verification_pending_or_rejected"
        else:
            allowed.add(i)
    changed = True
    while changed:
        changed = False
        for i in list(allowed):
            if any(d not in allowed for d in dependencies(parts, contract, i)):
                allowed.remove(i)
                reasons[i] = "required_section_not_ready"
                changed = True
    # Only dependencies that admit an execution order can enter a trajectory.
    ready: set[int] = set()
    pending = {i: set(dependencies(parts, contract, i)) for i in allowed}
    while pending:
        next_ready = {i for i, required in pending.items() if required <= ready}
        if not next_ready:
            reasons.update({i: "required_section_dependency_cycle" for i in pending})
            break
        ready.update(next_ready)
        for i in next_ready:
            del pending[i]
    return ready, reasons
