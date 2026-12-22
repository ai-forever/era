"""Independent owner evidence. Never rewrite a worker's report, or infer execution from documentation."""

from __future__ import annotations

from ..core import worker_report
from ..foundation.runtime_io import digest, is_sha256
from . import host_steps, intake_verdicts


def enrich(item: dict, row: dict, rows: list[dict]) -> dict:
    """Give the first observed nonempty read per public method, without parameter values or agent claims."""
    names = set(row["catalog"].split(","))
    reads: dict[str, dict] = {}
    for step in rows:
        method = step.get("read_method")
        if isinstance(method, str) and method in names and step["step"] > row["step"]:
            reads.setdefault(method, step)
    if not reads:
        return item
    entries = [f"Step {record['step']} {method} (HTTP 200, {record['shape']})" for method, record in reads.items()]
    history = "Observed nonempty reads in order: " + " → ".join(entries) + ". "
    result = history + item["result"]
    if len(result) > 4096:
        return item
    return dict(
        item,
        result=result,
        limits="Check current signatures and prerequisites. Inspect each response before choosing the next call. The prior order establishes no requirement or task completion.",
        check="The owner matched the catalogue names to later individually signed GET rows with status 200 and nonempty responses of the recorded shapes.",
        evidence=f"Signed read rows {digest(list(reads.values()))}. " + item["evidence"],
    )


def items(task: dict) -> list[dict]:
    """Project public method names only, removing repeated and conflicting catalogues."""
    if host_steps.EVENT not in task:
        return []
    rows = host_steps.checked(task, task[host_steps.EVENT])["rows"]
    once: dict[str, dict] = {}
    ambiguous = set()
    for row in rows:
        names = row.get("catalog")
        if not names:
            continue
        app = names.partition(".")[0]
        if app in once and once[app]["catalog"] != names:
            ambiguous.add(app)
        once.setdefault(app, row)
    selected = []
    for app, row in once.items():
        if app in ambiguous:
            continue
        methods = row["catalog"].replace(",", ", ")
        step = row["step"]
        evidence = f"Step {step}: GET /api_docs/api_descriptions returned HTTP 200, nonempty list for {app}. Signed public projection {digest(row)}"
        item = dict(
            type="tool",
            status="observed_success",
            goal=f"Locate documented read operations for {app}.",
            when=f"When inspecting the public API catalogue for {app}.",
            action=f"Step {step}: GET /api_docs/api_descriptions read the public catalogue for {app}.",
            result=f"The {app} catalogue listed these read operations: {methods}.",
            check="The owner verified one successful catalogue read, its nonempty list response and the public method names in the signed observation.",
            limits="Check current signatures and prerequisites before use. The lookup establishes documentation only. No listed method was verified by this lookup.",
            evidence=evidence,
        )
        selected.append(enrich(item, row, rows))
    return [] if worker_report.too_many(selected) else selected


def draft(original: dict, records: list[dict]) -> dict:
    """Keep the original outcome and bind a separate evidence journal to the host records."""
    return {
        "outcome": original["outcome"],
        "result": original["result"],
        "positive_experience": {"context_id": original["positive_experience"]["context_id"], "items": records},
        "journal": "\n".join(row["evidence"] for row in records),
    }


def approved_selection(task: dict, original: dict, record: dict) -> tuple[list[dict], list[str]]:
    """Rebuild the entire signed batch, then project its fully reviewed rows and bodies together."""
    expected = items(task)
    binding = original["positive_experience"]["context_id"]
    if (
        not isinstance(record, dict)
        or set(record) != {"items", "capture_sha256", "context_id", "review"}
        or original["positive_experience"]["items"] != []
        or original["outcome"] not in ("failure", "success")
        or not expected
        or record.get("context_id") != binding
        or record.get("capture_sha256") != digest(task[host_steps.EVENT])
        or record.get("items") != expected
    ):
        raise ValueError("catalog_evidence_mismatch")
    review = record["review"]
    current = draft(original, expected)
    raw = current["positive_experience"]
    keys = {"context_id", "round", "decision_sha256", "experience_sha256", "report_sha256", "review_sha256", "state", "questions"}
    v2 = isinstance(review, dict) and "catalog_decision_v2" in review
    if v2:
        keys.add("catalog_decision_v2")
    report_hash = intake_verdicts.catalog_report_sha256(current) if v2 else digest(current)
    if (
        not isinstance(review, dict)
        or set(review) != keys
        or review["context_id"] != binding
        or type(review["round"]) is not int
        or review["round"] != 1
        or not isinstance(review["questions"], list)
        or not is_sha256(review.get("decision_sha256"))
        or review["experience_sha256"] != digest(raw)
        or review["report_sha256"] != report_hash
        or review["review_sha256"] != digest({k: v for k, v in review.items() if k != "review_sha256"})
    ):
        raise ValueError("catalog_review_mismatch")
    if v2:
        positions = intake_verdicts.catalog_clear_positions(review, current)
    elif review["state"] == "ready" and not review["questions"]:
        # A committed v1 review never recorded the individual positive verdicts.
        positions = list(range(len(expected)))
    else:
        return [], []
    bodies = worker_report.proposals(raw, binding, "", observations=[r["evidence"] for r in expected])
    if len(bodies) != len(expected):
        raise ValueError("catalog_evidence_mismatch")
    return [expected[i] for i in positions], [bodies[i] for i in positions]


def approved(task: dict, original: dict, record: dict) -> list[str]:
    """Bodies in the same compact order used for admission and receipt indices."""
    return approved_selection(task, original, record)[1]
