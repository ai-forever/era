"""Validate a narrow factual reading or reconcile two independent readings."""

from __future__ import annotations

from hashlib import sha256
import re
from ..foundation.runtime_io import digest, is_sha256
from .channel_keys import compare_channels, project_channels, validate_channels
from .instruction_alignment import ConfirmAlignment, align, valid_alignment
from . import read_arbitration, read_paraphrase
from .fact_vocabulary import POLICY as VOCABULARY_POLICY
from .read_policy import SINGLE_POLICY, current_policy, no_catalog_question, simple_question, single_eligible, single_read
from .source_review import ConfirmSource, confirm_omission, confirm_target_app, valid_source_review
from .situation_fragments import TaskFragments, DUAL_POLICY, SPAN_FIELDS, valid_span, valid_constraint_span, literal_positions
from .situation_schema import DUAL_SCHEMA, SituationEncodingError
from .situation_scope import grounded_parts

_FIELDS = {
    "schema",
    "action_fragment_id",
    "goal",
    "relation",
    "constraints",
    "constraint_evidence",
    "coverage",
    "unresolved_discriminators",
    "subquestions",
    "requested_sources",
}
_BOUND = ("goal", "relation", "constraints", "coverage", "subquestions", "unresolved_discriminators", "source_conflicts", "allow_fallback")


def _require(test: bool) -> None:
    if not test:
        raise SituationEncodingError("invalid_independent_reading")


def _text(x: object) -> str:
    if not isinstance(x, str) or not x.strip() or max(len(x), len(x.casefold())) > 240:
        raise SituationEncodingError("invalid_instruction_label")
    return " ".join(x.casefold().split())


def _rows(rows: object, keys: set[str], *, allow_channel: bool = False) -> list[dict]:
    variants = [keys, keys | {"channel", "mode"}, keys | {"channel", "mode", "action_fragment_id"}] if allow_channel else [keys]
    if not isinstance(rows, list) or len(rows) > 64 or any(type(r) is not dict or set(r) not in variants for r in rows):
        raise SituationEncodingError("invalid_instruction_rows")
    return rows


def _literals(f: TaskFragments, rows: object, key: str) -> list[dict]:
    by_name = {}
    for row in _rows(rows, {key, "fragment_id"}, allow_channel=key == "constraint"):
        label = _text(row[key])
        span = f.constraint_span(label, row["fragment_id"])
        ref = (label, span["fragment_id"] if "channel" in row else "")
        _require(ref not in by_name)
        by_name[ref] = {"constraint": label, **span}
    return [by_name[k] for k in sorted(by_name)]


def _project(f: TaskFragments, out: dict) -> dict:
    _require(isinstance(out, dict) and set(out) == _FIELDS and out["schema"] == DUAL_SCHEMA)
    action = f.resolve(out["action_fragment_id"])
    goal, relation = out["goal"], out["relation"]
    if goal != "" or relation != "":
        goal, relation = _text(goal), _text(relation)
    constraints = _literals(f, out["constraint_evidence"], "constraint")
    _require(isinstance(out["constraints"], list) and len(out["constraints"]) == len(constraints))
    _require(sorted(_text(x) for x in out["constraints"]) == [c["constraint"] for c in constraints])
    _require(bool(goal) or not (constraints or out["subquestions"]))
    coverage = _literals(f, out["coverage"], "item")
    links = {
        (_text(r["constraint"]), r["fragment_id"].split("@")[0]): f.resolve(r["action_fragment_id"])["fragment_id"]
        for r in out["constraint_evidence"]
        if "action_fragment_id" in r
    }
    part_evidence = [dict(c, fragment_id=links.get((c["constraint"], c["fragment_id"]), c["fragment_id"])) for c in constraints]
    parts = grounded_parts(out["subquestions"], f, part_evidence)
    _require(len(parts) == len(out["subquestions"]))
    identity = dict(action, goal=goal, relation=relation)
    constraints, labels, channels = project_channels(out["constraint_evidence"], constraints, identity, parts, f)
    sources = []
    for row in _rows(out["requested_sources"], {"fragment_id", "kind", "name"}):
        kind = _text(row["kind"])
        _require(re.fullmatch(r"[\w-]+", kind) is not None)
        name = row["name"]
        _text(name)
        marker = f.constraint_span(name, row["fragment_id"])
        _require(f.task_text[marker["match_start"] : marker["match_end"]] == name)
        source = {"kind": kind, "name": name, **marker}
        _require(source not in sources)
        sources.append(source)
    questions: list[dict] = []
    for row in _rows(out["unresolved_discriminators"], {"feature", "fragment_id"}):
        feature = _text(row["feature"])
        span = f.resolve(row["fragment_id"])
        _require(all(q["feature"] != feature for q in questions))
        f.constraint_span(feature, row["fragment_id"])
        questions.append(dict(feature=feature, **span))
    return dict(
        goal=goal,
        relation=relation,
        action=action,
        constraints=constraints,
        labels=labels,
        channels=channels,
        coverage=coverage,
        sources=sorted(sources, key=digest),
        subquestions=sorted(parts, key=digest),
        unresolved_discriminators=sorted(questions, key=lambda q: q["feature"]),
    )


def _seal(result: dict) -> str:
    proof = result["encoding_evidence"]
    review = {k: v for k, v in proof["review"].items() if k != "binding"}
    return digest([{k: result.get(k) for k in _BOUND}, {**proof, "review": review}])


def seal_review(result: dict) -> None:
    """Bind the established address, named inputs and exclusions, leaving live observations mutable."""
    result["encoding_evidence"]["review"]["binding"] = _seal(result)


def _single_review(proof: dict, mode: str, action: dict, reading: dict) -> dict:
    labels = {"goal": reading["goal"], "relation": reading["relation"]}
    raw = {"schema": DUAL_SCHEMA, "action_fragment_id": action["fragment_id"], **labels}
    raw.update({k: [] for k in _FIELDS - raw.keys()})
    fa = digest(raw)
    decision = digest([SINGLE_POLICY, VOCABULARY_POLICY, mode, proof["task_sha256"], proof["scope_sha256"], fa])
    return dict(mode=mode, action=action, fa=fa, reading=labels, coverage=[], sources=[], vocabulary=VOCABULARY_POLICY, decision_sha256=decision)


def review_fact(f: TaskFragments, base: dict, fa: dict) -> dict | None:
    """Issue a one-reader receipt only for a complete unrestricted factual question."""
    mode = current_policy()
    if mode == "dual" or len(f.items) != 1 or not simple_question(f.task_text):
        return None
    reading = _project(f, fa)
    if any(v for k, v in reading.items() if k not in {"goal", "relation", "action"}):
        return None
    if any(base.get(k) for k in ("coverage", "subquestions", "unresolved_discriminators", "source_conflicts")):
        return None
    result = dict(
        base,
        goal=reading["goal"],
        relation=reading["relation"],
        allow_fallback=False,
        coverage=[],
        subquestions=[],
        unresolved_discriminators=[],
        source_conflicts={},
    )
    if not single_eligible(f.task_text, result):
        return None
    proof: dict = dict(schema=DUAL_SCHEMA, scope_sha256=f.scope_sha256, task_sha256=f.task_sha256, claim_policy=SINGLE_POLICY, constraint_evidence=[])
    proof["review"] = _single_review(proof, mode, reading["action"], fa)
    _require(proof["review"]["fa"] == digest(fa))
    result["encoding_evidence"] = proof
    seal_review(result)
    return result


def _validate_fact(result: dict, proof: dict, rev: dict) -> None:
    _require({"action", "mode", "reading"} <= rev.keys())
    action, mode, labels = rev["action"], rev["mode"], rev["reading"]
    _require(proof.get("schema") == DUAL_SCHEMA and proof["constraint_evidence"] == [] and "source_conflict_evidence" not in proof)
    _require(mode in ("single", "selective") and type(action) is dict and set(action) == SPAN_FIELDS and valid_span(action, proof))
    _require(type(labels) is dict and set(labels) == {"goal", "relation"} and all(_text(v) == result[k] for k, v in labels.items()))
    text = action["source_quote"]
    _require(action["start"] == 0 and sha256(text.encode("utf-8")).hexdigest() == proof["task_sha256"])
    _require(single_eligible(text, result) and result.get("allow_fallback") is False)
    expected = _single_review(proof, mode, action, labels)
    _require(rev == dict(expected, binding=_seal(result)))


def validate_review(result: dict) -> None:
    """Revalidate the sealed structure when reopening a task without interpreting the instruction again."""
    proof = result["encoding_evidence"]
    rev = proof.get("review")
    if single_read(result):
        _require(type(rev) is dict)
        _validate_fact(result, proof, rev)
        return
    _require(proof.get("claim_policy") == DUAL_POLICY)
    _require(
        isinstance(rev, dict)
        and set(rev) - {"channels", "alignment", "source_review", "arbitration"} == {"fa", "verifier", "action", "coverage", "sources", "binding"}
    )
    _require(all(is_sha256(rev[k]) for k in ("fa", "verifier", "binding")) and _seal(result) == rev["binding"])
    if "arbitration" in rev:
        _require(read_arbitration.valid(result, rev["arbitration"]))
    if "alignment" in rev:
        alignment = rev["alignment"]
        _require("channels" not in rev and type(alignment) is dict)
        if alignment.get("method") == "dual_paraphrase":
            _require(read_paraphrase.valid(result, alignment))
        else:
            _require(valid_alignment(result, alignment))
    _require(isinstance(rev["action"], dict) and valid_span(rev["action"], proof))
    if "channels" in rev:
        validate_channels(result, proof, rev["channels"])
    for key in ("coverage", "sources"):
        _require(isinstance(rev[key], list) and len(rev[key]) <= 64)
        for row in rev[key]:
            _require(isinstance(row, dict))
            if key == "coverage":
                _require(valid_constraint_span(row, proof))
            else:
                _require(isinstance(row.get("kind"), str) and re.fullmatch(r"[\w-]+", row["kind"]) is not None)
                _require(valid_constraint_span({**row, "constraint": row.get("name")}, proof))
                a, b = row["match_start"] - row["start"], row["match_end"] - row["start"]
                _require(row["source_quote"][a:b] == row["name"])
    _require([r["constraint"] for r in rev["coverage"]] == result["coverage"])
    if "source_review" in rev:
        _require(valid_source_review(result, rev["source_review"]))


def _bind_legacy_modifier(f: TaskFragments, fa: dict, verifier: dict, left: dict, right: dict) -> None:
    """Resolve only a main action followed by a single, complete legacy method fragment."""
    if len(f.items) != 2 or left["action"] == right["action"]:
        return
    if any(left[k] or right[k] for k in ("constraints", "subquestions", "coverage", "sources", "unresolved_discriminators")):
        return
    if len(left["channels"]) != 1 or len(right["channels"]) != 1:
        return
    if any("action_fragment_id" in row for reading in (fa, verifier) for row in reading["constraint_evidence"]):
        return
    head = f.items[0]["fragment_id"]
    a, b = left["channels"][0], right["channels"][0]
    if a["channel"] == a["constraint"] or not f.standalone_modifier(head, a):
        return
    if {**a, "action_fragment_id": head} != {**b, "action_fragment_id": head}:
        return
    # Retain hashes of both raw readings. Never override an explicit link.
    for item in (left, right):
        item["action"] = f.resolve(head)
        item["channels"][0]["action_fragment_id"] = head


def _catalog_proof(f: TaskFragments, base: dict, first: dict, second: dict, confirm_target: ConfirmSource | None = None) -> dict | None:
    """Bind only a public application name, never infer an address from a disputed reading."""
    if any(base.get(k) for k in ("constraints", "source_conflicts", "unresolved_discriminators", "batch_restriction")):
        return None
    names = set()
    for reading in (first, second):
        if any(reading[k] for k in ("constraints", "labels", "unresolved_discriminators")) or len(reading["sources"]) > 1:
            return None
        for source in reading["sources"]:
            name = source["name"]
            if source["kind"] not in {"app", "application", "service"} or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
                return None
            if len(literal_positions(name, f.task_text)) != 1:
                return None
            names.add(name.lower())
    if not names and no_catalog_question(f.task_text):
        return None
    if not names and confirm_target is not None and not any(k.startswith("source.") for k in base.get("facts", {})):
        return confirm_target_app(f, first["action"]["fragment_id"], confirm_target)
    if len(names) != 1:
        return None
    return dict(app=names.pop(), task_sha256=f.task_sha256, readers=[bool(first["sources"]), bool(second["sources"])])


def agree(
    f: TaskFragments,
    base: dict,
    fa: dict,
    verifier: dict,
    *,
    confirm_alignment: ConfirmAlignment | None = None,
    confirm_source: ConfirmSource | None = None,
    confirm_target: ConfirmSource | None = None,
    original_readings: list[dict] | None = None,
    arbitrate: read_arbitration.Arbitrate | None = None,
    observation_only: bool = False,
) -> tuple[dict, list[tuple[str, str, dict]]]:
    """Reconcile grounded readings before any lookup. Trusted owner restrictions remain cumulative."""
    primary = _project(f, fa)
    other = _project(f, verifier)
    _bind_legacy_modifier(f, fa, verifier, primary, other)
    left, right = primary.pop("channels"), other.pop("channels")
    differences = {k for k in primary if primary[k] != other[k]}
    channels: list[dict] = []
    try:
        channels = compare_channels(left, right)
    except SituationEncodingError as exc:
        if str(exc) != "independent_readings_disagree":
            raise
        differences.add("channels")
    receipt = None
    source_receipt = None
    final = None
    if differences and read_arbitration.enabled():
        final = read_arbitration.choose(f, base, original_readings or [fa, verifier], primary, other, differences, observation_only, arbitrate)
        if final["decision"] == "verifier":
            primary = other
        differences.clear()
    if confirm_source is not None and not left and not right and "sources" in differences and differences <= {"sources", "goal", "relation", "subquestions"}:
        confirmed = confirm_omission(f, base, primary, other, [digest(fa), digest(verifier)], confirm_source, confirm_alignment)
        if confirmed is not None:
            primary, receipt, source_receipt = confirmed
            differences.clear()
    if differences and not left and not right and differences <= {"goal", "relation", "subquestions"}:
        resolved = align(f, base, primary, other, confirm_alignment)
        if resolved is None and differences <= {"goal", "relation"}:
            resolved = read_paraphrase.reconcile(f, base, primary, other, [digest(fa), digest(verifier)], confirm_alignment)
        if resolved is not None:
            primary, receipt = resolved
            differences.clear()
    if differences:
        # Labels are derived from constraints and channel keys. Do not expose
        # redundant internal keys or either reading's contents in the receipt.
        if "labels" in differences:
            differences.remove("labels")
            if "channels" not in differences:
                differences.add("constraints")
        problem = SituationEncodingError("independent_readings_disagree")
        problem.disagreement_fields = tuple(sorted(differences))
        if not left and not right and differences <= {"goal", "relation", "sources", "subquestions"}:
            problem.catalog_evidence = _catalog_proof(f, base, primary, other, confirm_target)
        raise problem
    sources = primary["sources"]
    review = dict(fa=digest(fa), verifier=digest(verifier), action=primary["action"], coverage=primary["coverage"], sources=sources)
    if channels:
        review["channels"] = channels
    if receipt is not None:
        review["alignment"] = receipt
    if source_receipt is not None:
        review["source_review"] = source_receipt
    proof = dict(
        schema=DUAL_SCHEMA,
        scope_sha256=f.scope_sha256,
        task_sha256=f.task_sha256,
        claim_policy=DUAL_POLICY,
        constraint_evidence=primary["constraints"],
        review=review,
    )
    constraints = sorted(set(base["constraints"]) | set(primary["labels"]))
    _require(len(constraints) <= 64)
    result = {
        **base,
        "allow_fallback": False,
        "goal": primary["goal"],
        "relation": primary["relation"],
        "constraints": constraints,
        "coverage": [r["constraint"] for r in primary["coverage"]],
        "subquestions": primary["subquestions"],
        "unresolved_discriminators": primary["unresolved_discriminators"],
        "encoding_evidence": proof,
    }
    if final is not None:
        read_arbitration.bind(result, f, final)
    return result, [(s["kind"], s["name"], f.resolve(s["fragment_id"])) for s in sources]
