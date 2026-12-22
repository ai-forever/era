"""Independent, task-bound factual readings. No model or storage access here."""

from __future__ import annotations

from ..foundation.runtime_io import digest, is_sha256
from ..foundation.semantic_protocol import DECLARED_PREFIX, is_declared_number
from ..foundation.task_fact_protocol import BATCH_FIELDS
from . import entity_facts, semantic_fields
from .situation_fragments import TaskFragments

POLICY = "era-dual-reading-v1"


def _batch(fragments: TaskFragments, fields: list[str], answer: dict) -> dict[str, dict]:
    graph = entity_facts.project(fragments, answer)
    target = graph["target"]
    cells = {c["field"]: c for c in graph["facts"] if c["entity"] == target}
    number = cells.get("batch.serial", {})
    if not target or number.get("state") != "known":
        return {}
    status = cells.get("batch.status")
    if status and status["state"] != "known":
        if status.get("reason") != "negated" or status.get("excluded") != ["cancelled"]:
            return {}
        status = None
    state = status["value"] if status else None
    # Cancellation must never unlock a number-only card. Its own action
    # requires a declared status and a separate signed confirmation.
    if state == "cancelled" and "batch.status" not in fields:
        return {}
    subject = next(row["span"] for row in answer["entities"] if row["id"] == target)
    claims = {r["id"]: r for r in answer["claims"]}
    serial_span = min(claims[uid]["span"] for uid in number["claims"])
    result = {}
    for key in fields:
        is_status = key == "batch.status"
        cell = status if is_status else number
        if not cell:
            continue
        i, j = min(claims[uid]["span"] for uid in cell["claims"])
        result[key] = dict(
            value=cell["value"],
            role="status" if is_status else "identifier",
            start=i,
            end=j,
            subject=fragments.task_text[subject[0] : subject[1]],
            subject_start=subject[0],
            subject_end=subject[1],
            serial=number["value"],
            serial_span=serial_span,
            status=state,
        )
    return result


def _project(f: TaskFragments, domain: str, fields: list[str], answer: dict) -> dict[str, dict]:
    if domain == "batch" and set(fields).issubset(BATCH_FIELDS):
        return _batch(f, fields, answer)
    if domain == "fields" and fields == semantic_fields.eligible_fields(fields):
        return semantic_fields.project(f, fields, answer)
    raise ValueError("unapproved_semantic_domain")


def _literal(value: object, integral: bool) -> object:
    if integral and isinstance(value, str):
        # A legacy numeric field can represent a canonical decimal string, never a padded code.
        if len(value) <= 240 and value.isascii() and value.isdecimal() and str(int(value)) == value:
            return int(value)
        return None
    return value


def _agreement(key: str, a: dict, b: dict, record: dict) -> bool:
    if digest(a) == digest(b):
        return True
    if is_declared_number(key):
        # Only the representation of the validated number may differ. The
        # original readings and the type-sensitive receipt stay intact.
        return a["value"] == b["value"] and digest({**a, "value": b["value"]}) == digest(b)
    # In a linked revision the same noun can be cited at either end. Require
    # identical old/new predicates, polarity, evidence and replacement edges.
    if a["role"] != "possession" or not a.get("evidence_end"):
        return False
    if digest({**a, "subject_start": b["subject_start"], "subject_end": b["subject_end"]}) != digest(b):
        return False
    signatures = []
    anchors = set()
    mentioned: set[str] = set()
    for role in ("fa", "verifier"):
        answer = record[role]
        if len(answer["entities"]) != 1 or len(answer["claims"]) != 2:
            return False
        owner = answer["entities"][0]
        rows = sorted(answer["claims"], key=lambda c: c["span"])
        old, new = rows
        if new["replaces"] != [old["id"]] or old["replaces"] or old["fragment_id"] == new["fragment_id"]:
            return False
        if any(c["field"] != key or c["entity"] != owner["id"] for c in rows):
            return False
        mentioned.update(c["fragment_id"] for c in rows)
        anchors.add(owner["fragment_id"])
        signatures.append(digest([{k: v for k, v in c.items() if k not in ("id", "entity", "replaces")} for c in rows]))
    return anchors == mentioned and signatures[0] == signatures[1]


def decide(f: TaskFragments, record: dict) -> tuple[list[dict], dict[str, str]]:
    """Compare two independently grounded readings by meaning and occurrence, not local graph IDs."""
    fields = record["fields"]
    if not fields or sorted(set(fields)) != fields or record["policy"] != POLICY or record["scope"] != f.scope_sha256 or record["text"] != f.task_sha256:
        raise ValueError("invalid_semantic_scope")
    requests = (record.get("fa_request"), record.get("verifier_request"))
    if not all(is_sha256(r) for r in requests) or requests[0] == requests[1]:
        raise ValueError("invalid_independent_requests")
    # Only the historical aliases permit integer ID conversions. A declared
    # identifier remains a string even when a card compares it to a number.
    integers = record["integer_fields"]
    if not isinstance(integers, list) or any(k not in fields or k.startswith(DECLARED_PREFIX) for k in integers):
        raise ValueError("invalid_integer_fields")
    a, b = (_project(f, record["domain"], fields, record[role]) for role in ("fa", "verifier"))
    results = []
    outcomes: dict[str, str] = {}
    reading = digest(record)
    for key in fields:
        if key not in a and key not in b:
            outcomes[key] = "not_established"
            continue
        if key not in a or key not in b or not _agreement(key, a[key], b[key], record):
            outcomes[key] = "independent_readings_disagree"
            continue
        cell = a[key]
        value = _literal(cell["value"], key in integers and cell["role"] == "identifier")
        if value is None:
            outcomes[key] = "identifier_not_representable"
            continue
        source = {
            "policy": POLICY,
            "domain": record["domain"],
            "scope_sha256": f.scope_sha256,
            "task_sha256": f.task_sha256,
            "reading": reading,
            "fact": key,
            "witness": cell,
        }
        results.append({"fact": key, "value": value, "source": source})
        outcomes[key] = "confirmed"
    # Compare the whole group before exporting any alias. Losing the status
    # proof must never turn a known cancellation into an ordinary lookup.
    if record["domain"] == "batch" and outcomes.get("batch.status") != "confirmed":
        kept = []
        for item in results:
            if item["fact"] in BATCH_FIELDS - {"batch.status"} and item["source"]["witness"].get("status") == "cancelled":
                outcomes[item["fact"]] = "cancelled_status_not_resolved"
            else:
                kept.append(item)
        results = kept
    return results, outcomes


def binding(source: dict, value: object) -> dict:
    """Bind the delivered scalar including its exact type to the recorded joint decision."""
    return {"policy": POLICY, "sha256": digest([source, value])}


def verify(f: TaskFragments, source: dict, value: object, key: str, saved: dict, link: dict) -> bool:
    """Rebuild the accepted projection from the two immutable answers without another dispatch."""
    try:
        if source.get("policy") != POLICY or source["fact"] != key or binding(source, value) != link:
            return False
        record = saved["readings"][source["domain"]]
        if source["reading"] != digest(record):
            return False
        items, _ = decide(f, record)
        return any(
            item["fact"] == key and type(item["value"]) is type(value) and item["value"] == value and digest(item["source"]) == digest(source) for item in items
        )
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        return False
