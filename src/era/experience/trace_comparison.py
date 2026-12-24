"""Additional necessary checks for explicit, authenticated cross-implementation comparisons.

A matching receipt is insufficient by itself. The independent verifier still assesses
the applicability, evidence of use and attribution of the exact delivered version.
"""

from __future__ import annotations

import json
import re


SCHEMA = "era-trace-comparison-v1"


def consistent(event: dict, output: dict, card: dict) -> bool:
    """Check that the observed tool call matches the card and its reported output."""
    args = event.get("arguments")
    if not isinstance(args, dict):
        return False
    if event.get("event") != "tool_result" or event.get("status") != "completed" or type(event.get("exit_code")) is not int or event["exit_code"] != 0:
        return False
    if not isinstance(output.get("reference_method"), str) or not output["reference_method"].strip():
        return False
    for binding, key in (("artifact_id", "id"), ("version", "version"), ("content_sha256", "content_sha256")):
        if not card.get(key) or type(args.get(binding)) is not type(card[key]) or args[binding] != card[key]:
            return False
    if not isinstance(args.get("program"), str) or not args["program"].strip() or "input" not in args:
        return False
    for key in ("artifact_id", "version", "content_sha256", "input", "program"):
        if json.dumps(output.get(key), sort_keys=True) != json.dumps(args[key], sort_keys=True):
            return False
    if not all(type(output.get(k)) is int for k in ("output", "reference", "group_count")):
        return False
    if output["output"] != output["reference"] or output["group_count"] <= 0:
        return False
    trace = output.get("operator_trace_sha256")
    if not isinstance(trace, str) or not re.fullmatch("[0-9a-f]{64}", trace) or trace != output.get("reference_trace_sha256"):
        return False
    return all(
        output.get(k) is True for k in ("exact_match", "output.matches_reference", "trace_match", "mapped_equal", "group_starts_equal", "group_scores_equal")
    )


def contradictions(payload: dict) -> set[str]:
    """Fail closed on mismatches without turning a successful comparison into approval."""
    evidence = payload.get("execution_evidence") or {}
    entries = evidence.get("journal_entries") or {}
    if evidence.get("provenance") != "authenticated_session_adapter":
        return set()
    blocked = set()
    for app in payload.get("applications", ()):
        if app.get("claimed_local_result") != "success":
            continue
        card = app.get("delivered") or {}
        for index in app.get("cited_journal_indexes", ()):
            event = entries.get(str(index), entries.get(index))
            if not isinstance(event, dict) or not isinstance(event.get("output"), str):
                continue
            try:
                output = json.loads(event["output"])
            except (ValueError, RecursionError):
                continue
            if not isinstance(output, dict) or output.get("comparison_schema") != SCHEMA:
                continue
            if not consistent(event, output, card):
                blocked.add(card["id"])
    return blocked


_AUTHOR_FLAGS = ("exact_match", "output.matches_reference", "trace_match", "mapped_equal", "group_starts_equal", "group_scores_equal")
_AUTHOR_TRACES = ("operator_trace_sha256", "reference_trace_sha256")
_AUTHOR_NUMBERS = ("output", "reference", "group_count")
_AUTHOR_OUTPUT = {
    "comparison_schema",
    "reference_method",
    "standard",
    "revision",
    "program",
    "sample",
    "input",
    *_AUTHOR_FLAGS,
    *_AUTHOR_TRACES,
    *_AUTHOR_NUMBERS,
}
_AUTHOR_CONTRACT = re.compile(
    r"Use specification (?P<standard>[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}) revision (?P<revision>[1-9]\d{0,15})\. "
    r"Operator (?P<operator>local_workflow|local_example)\. "
    r"source\.specification\.id=(?P=standard), source\.specification\.revision=(?P=revision), "
    r"(?:source\.specification\.rule_sha256=(?P<rule>[a-f0-9]{64}), )?"
    r"tool\.(?P=operator)\.available=true, input\.matches_schema=true "
    r"\(list of (?P<lo>[1-9]\d{0,5}) to (?P<hi>[1-9]\d{0,5}) integers from "
    r"(?P<minimum>-?\d{1,15}) to (?P<maximum>-?\d{1,15}) inclusive\)\."
)
_AUTHOR_ACTION = re.compile(
    r"(?:^| )Run (?P<operator>local_workflow|local_example) on the current input\. Steps: "
    r"(?P<program>[a-z][a-z_]{0,39}(?: \| [a-z][a-z_]{0,39}(?::[1-9][0-9]{0,5})?){1,15})\.\Z"
)


def _unique_pairs(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ambiguous_comparison")
    return obj


def _author_binding(item: dict, event: dict, output: dict) -> list[str] | None:
    """Bind the submitted procedure itself, even after an explanatory prefix was added."""
    if not isinstance(item, dict) or item.get("type") != "procedure" or item.get("status") != "observed_success":
        return None
    action, when = item.get("action"), item.get("when")
    if not isinstance(action, str) or not isinstance(when, str):
        return None
    suffix = _AUTHOR_ACTION.search(action)
    contract = _AUTHOR_CONTRACT.fullmatch(when)
    program_ok = suffix and suffix["program"] == output.get("program")
    identity_ok = contract and (
        contract["standard"] == output.get("standard") and type(output.get("revision")) is int and int(contract["revision"]) == output["revision"]
    )
    if not (identity_ok or program_ok):
        return None
    issues = []
    if not program_ok or len(action.splitlines()) != 1 or len(re.findall(r"\bsteps\s*:", action, re.I)) != 1:
        issues.append("action_mismatch")
    if not identity_ok:
        issues.append("specification_mismatch")
    if not suffix or not contract or suffix["operator"] != contract["operator"] or event.get("tool_name") != suffix["operator"]:
        issues.append("operator_mismatch")
    if contract:
        if (contract["operator"] == "local_example") != bool(contract["rule"]):
            issues.append("rule_binding_mismatch")
        data = output.get("input")
        if type(data) is list and all(type(x) is int for x in data):
            lo, hi = int(contract["lo"]), int(contract["hi"])
            if not lo <= len(data) <= hi or not all(int(contract["minimum"]) <= x <= int(contract["maximum"]) for x in data):
                issues.append("outside_declared_domain")
            if output.get("sample") in ("min_length", "max_length") and len(data) != (lo if output["sample"] == "min_length" else hi):
                issues.append("sample_mismatch")
    return issues


def _author_issues(event: dict, output: dict) -> list[str]:
    """The owner already authenticated the event. Validate shape and exact typed arguments."""
    issues = []
    if (
        event.get("effect") != "read_only"
        or event.get("status") != "completed"
        or type(event.get("exit_code")) is not int
        or event["exit_code"] != 0
        or any(event.get(k) for k in ("error", "error_type", "redacted"))
    ):
        issues.append("invalid_observation")
    if set(output) != _AUTHOR_OUTPUT or output.get("sample") not in ("example", "min_length", "max_length"):
        issues.append("invalid_comparison")
    if not isinstance(output.get("reference_method"), str) or not output["reference_method"].strip():
        issues.append("missing_reference_method")
    args = event.get("arguments")
    if not isinstance(args, dict) or set(args) != {"program", "input"}:
        issues.append("invalid_arguments")
    else:
        if args["program"] != output.get("program") or not isinstance(args["program"], str):
            issues.append("program_mismatch")
        if not all(type(v) is list and v and all(type(n) is int for n in v) for v in (args["input"], output.get("input"))) or args["input"] != output["input"]:
            issues.append("input_mismatch")
    if not all(type(output.get(k)) is int for k in _AUTHOR_NUMBERS) or output["group_count"] <= 0:
        issues.append("invalid_numbers")
    if not all(type(output.get(k)) is bool for k in _AUTHOR_FLAGS):
        issues.append("invalid_flags")
    if not all(isinstance(output.get(k), str) and re.fullmatch("[0-9a-f]{64}", output[k]) for k in _AUTHOR_TRACES):
        issues.append("invalid_digest")
    return issues


def _snapshot(record: dict, lines: list[str]) -> None:
    """Optional disclosure of a trace already committed by both host observations.

    The journal is untrusted. An array may be projected as evidence only when
    its canonical bytes are pinned by both digests of the matching tool run.
    """
    from hashlib import sha256

    prefix = "Trace snapshot " + record["input_sha256"] + " "
    attachments = [line[len(prefix) :] for line in lines if line.startswith(prefix)]
    if not attachments:
        return
    try:
        if len(attachments) != 1:
            raise ValueError
        trace = json.loads(attachments[0], object_pairs_hook=_unique_pairs)
        if type(trace) is not dict or set(trace) != {"mapped", "group_starts", "group_scores"}:
            raise ValueError
        if not all(type(values) is list and all(type(v) is int for v in values) for values in trace.values()):
            raise ValueError
        if (
            len(trace["mapped"]) != record["input_length"]
            or len(trace["group_starts"]) != record["group_count"]
            or len(trace["group_scores"]) != record["group_count"]
        ):
            raise ValueError
        payload = json.dumps(trace, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if not sha256(payload).hexdigest() == record["operator_trace_sha256"] == record["reference_trace_sha256"]:
            raise ValueError
    except (ValueError, RecursionError):
        record["issues"].append("invalid_trace_snapshot")
    else:
        record["trace_snapshot"] = trace


def author_comparisons(entries: list[dict], journal: str, items: list[dict]) -> list[dict]:
    """Project author-side comparison evidence for FA, without granting any approval.

    Only the owner may supply entries, from _practice_journal of this exact
    task after host authentication. Worker text never creates an observation.
    Match means agreement of reported results and trace digests for a single
    signed input, not a local rerun, proof of general validity or acceptance.
    """
    from hashlib import sha256

    if not isinstance(journal, str) or not isinstance(entries, list) or not isinstance(items, list):
        return []
    lines = journal.splitlines()
    result = []
    groups: dict[tuple, list[dict]] = {}
    for index, event in enumerate(entries, 1):
        if not isinstance(event, dict) or event.get("event") != "tool_result":
            continue
        raw = event.get("output")
        if not isinstance(raw, str) or SCHEMA not in raw:
            continue
        try:
            observed = json.loads(raw, object_pairs_hook=_unique_pairs)
            stamp = sha256(raw.encode()).hexdigest()
        except (ValueError, RecursionError):
            continue
        if not isinstance(observed, dict) or observed.get("comparison_schema") != SCHEMA:
            continue
        # Reader receipts have a versioned artifact binding and cannot serve
        # as an author's own execution of a new proposal.
        if {"artifact_id", "version", "content_sha256"} & observed.keys():
            continue
        for position, item in enumerate(items):
            issues = _author_binding(item, event, observed)
            if issues is None:
                continue
            if lines.count(raw) != 1:
                issues.append("journal_output_mismatch")
            issues.extend(_author_issues(event, observed))
            record: dict = dict(item=position, journal_index=index, output_sha256=stamp, issues=issues)
            if not issues:
                data = observed["input"]
                record.update(
                    tool_name=event["tool_name"], input_length=len(data), input_sha256=sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()
                )
                record.update({k: observed[k] for k in ("standard", "revision", "program", "sample", *_AUTHOR_NUMBERS, *_AUTHOR_FLAGS, *_AUTHOR_TRACES)})
                if observed["operator_trace_sha256"] != observed["reference_trace_sha256"]:
                    issues.append("trace_digest_mismatch")
                if observed["output"] != observed["reference"]:
                    issues.append("output_mismatch")
                issues.extend(k for k in _AUTHOR_FLAGS if not observed[k])
                if not issues:
                    _snapshot(record, lines)
                groups.setdefault((position, observed["sample"]), []).append(record)
            record["status"] = "contradiction" if issues else "matched"
            result.append(record)
    for group in groups.values():
        if len(group) > 1:
            for record in group:
                record["issues"].append("ambiguous_sample")
                record["status"] = "contradiction"
    return result
