"""Evidence review by the fact author's FA, before novelty and the independent panel."""

from __future__ import annotations

import json
import re
from collections import Counter

from ..core import fact_binding, fact_scope
from ..foundation.runtime_io import digest
from . import fact_investigation as investigation
from .intake_verdicts import require

PROMPT = """
For Type: fact evaluate three hypotheses in this SAME review. First identify what this record
can be used for. Apply the following evidence standard consistently to the field checks and H1-H3.
An observation of a report with explicit uncertainty can support only a provisional attribution.
For this use, compare the account with the proposed statement. Ask whether the report could
be misquoted, missing conditions, misattributed, out of date or contradicted. For an assertion
of verified occurrence assess the occurrence itself. Do not mix the two standards.
Determine the proposition from the original task and the complete item together. When an
inquiry asks what a particular record reports and the author explicitly limits the result
to that account, its statement is the content attributed to the record. Check the actual
subject, value and every qualification against the entire available record. Identify a
specific observation beyond a repeated assertion that distinguishes the strongest rival
reading. A checkable cross-reference, ordering or recorded comparison inside one source
may help discriminate interpretations. It is not independent confirmation. A comparison
limited to that record cannot warrant completeness of an external collection. Require
external support if the claim or the task extends beyond the source. Never infer that a
quoted assertion is credible from attribution alone. Withhold on an unresolved contradiction,
missing scope, untraceable conclusion or unsupported change to the original task.
Return fact_checks in fact_context order. Include item, assessment, relation, compared, support,
question and findings. Use the complete findings format on every row. Do not output reasoning.

H1 — the claim is supported at its stated scope. h1=direct if a concrete observation, measurement
or execution record supports it. h1=traceable if a specific, checkable account links the precise
event to its origin. h1=bare if all that remains is a repeated conclusion. h1=missing otherwise.
For findings.anchor copy a short exact, distinctive observation or provenance detail from a
journal passage, excluding metadata. Include the relevant participant or value together with
the additional observation. A bare attribution, part of a word, or the statement with an
introductory source label is insufficient. Use "" if no such evidence is present. Do not borrow
an observation from a different item. Always return findings. The shorter schema is legacy only.
H2 — test for error. h2=contradiction for an incompatible observation or reversed polarity,
material_gap for unsupported inference or an unresolved material alternative, no_conflict otherwise.
H3 — test scope. h3=matched, ambiguous or mismatch for place, region, time, direction, quantities,
units, actors and conditions. Distinguish correction from a separate event and intent from outcome.

Track dependence between the accounts. dependence=single for one, shared for copies or a common
origin, distinct for separately grounded observations, unknown when independence is not established.
A quotation can be evidence for a limited attributed report without proving the event. Treat a
grounded account as reported when all of the following hold: the passage provides an identifiable
path back to an observation beyond the conclusion, the statement preserves the entire assertion,
its limits are explicit, and the available evidence discloses no material contradiction.
Evaluate the additional context in the complete passages even when the supporting excerpts overlap.
The absence of independent verification is not by itself a gap for this limited use. Unknown
dependence is allowed at this level. Use traceable, no_conflict and matched if those tests pass.
Do not require a separate investigation to check the event just to attribute a report. A
check of the wording against the complete passage is relevant to this limited observation.
Repeated assertions, a citation label, institution name, prestige, author score, source type or
number of sources alone never establish an event. Do not infer independence from different wording.
Use the same criteria irrespective of domain and medium. A copy adds no weight. If every account
only rewords the conclusion, mark restated. Distinguish a repeated assertion from a genuine record
of observation. Distinct passages count texts, not independent observations. verified_origins counts
fresh observations checked by the owner for this exact claim and citation. Only this count can
establish owner verification. With such support, repeated text is not itself a reason to block.
Check scope and contradictions even then. No report can be promoted to confirmed by this review.

Compare ALL memory entries, listing their numeric indices in compared. relation=none for no peers,
different_scope for other events, complements for new details, agrees for repetition, conflicts for
competing accounts of the same fact. Memory may be wrong. Related observations may suggest a
question but never prove a claim. Author reputation may inform scrutiny only, never decide truth.
assessment=reported for grounded limited attribution, corroborated for additional distinct support,
contradicted for a source conflict, restated for circular support, insufficient for a material gap.
For supported reports copy the full evidence field into support. Otherwise use "". A paraphrase
can be valid when the entire proposition is preserved and the literal citation is separate.

When evidence is missing, restated, inconsistent, duplicate_only without verified origins, or the
first review finds a memory conflict, use question for ONE concrete check about an existing
observation that would distinguish the most plausible alternatives. Reuse this exact wording for
the check field. Focus on the most consequential gap, acknowledging earlier answers. If the
difference is documented by new evidence, return corroborated and let the panel adjudicate.
Ask no question for a well grounded, unambiguous report. Use question="" in that case.
For a single provenance gap ask about the missing observation in check only. Re-evaluate the
other fields but do not require changes to otherwise complete fields. For different gaps ask
separate specific questions. Keep the report pending when the author cannot supply evidence.
No new work. Never identify other reporters, stored alternatives, internal identifiers or scores.

Act as an investigator. First distinguish what the author personally observed, what someone
asserted, and what the proposed fact would commit us to. Consider a false claim, an honest
mix-up, a different event, and a genuine correction of memory. Identify the observation on
which those explanations predict different answers. Ask about it without suggesting an answer.
On the next turn compare that prediction with what the author actually supplied. Check for a
changed story, an abandoned premise and evidence for the original claim. An alternative period
or a preliminary schedule need not disprove a final record. Do not infer intent to deceive.
Judge the substance of the answer, never its length. A short observation that locates the
decisive entry can settle the question. A detailed retelling or "unknown" adds no evidence.
Stop once the available evidence is sufficient at this scope. Never invent another requirement.

Include conclusion on every fact. Use outcome=sufficient for a grounded, limited statement,
unresolved when a material alternative survives, or refuted ONLY if a follow-up observation
disproves this very assertion at the same scope and the matching owner-confirmed memory
corroborates that conclusion. Never refute on silence, prestige, lack of corroboration or
disagreement alone. When refuted use assessment=contradicted, relation=conflicts, h2=contradiction,
h3=matched, question="", support="", and copy the decisive excerpt from the NEW reply into
findings.anchor. Set peer to the matching memory index, otherwise -1. In basis give a single
short factual justification in the author's language, no private reasoning or instructions.
Use the full format with findings and conclusion. Older variants are for stored records only.
"""

_ASSESS = ("reported", "corroborated", "contradicted", "insufficient", "restated")
_REL = ("none", "agrees", "conflicts", "different_scope", "complements")


def extend(fmt: dict) -> None:
    """Extend only this fact-bearing FA request. Ordinary intake and catalogue receipts stay unchanged."""
    schema = fmt["json_schema"]["schema"]
    props = dict(
        item={"type": "integer"},
        assessment={"type": "string", "enum": list(_ASSESS)},
        relation={"type": "string", "enum": list(_REL)},
        compared={"type": "array", "items": {"type": "integer"}},
        support={"type": "string"},
        question={"type": "string"},
    )
    detailed = dict(props, findings=investigation.schema())
    summary = dict(outcome={"type": "string", "enum": ["sufficient", "unresolved", "refuted"]}, peer={"type": "integer"}, basis={"type": "string"})
    assessed = dict(detailed, conclusion=dict(type="object", properties=summary, required=list(summary), additionalProperties=False))
    schema["properties"]["fact_checks"] = {
        "type": "array",
        "items": {"anyOf": [dict(type="object", properties=p, required=list(p), additionalProperties=False) for p in (assessed, detailed, props)]},
    }
    schema["required"].append("fact_checks")


def _wording(value: str) -> str:
    return " ".join(re.findall(r"\w+", fact_binding.norm(value)))


def _records(journal: str) -> list[str]:
    # Only actual passages count here. Do not count the author's summary, task text or a belief as a second observation.
    records = []
    lines = journal.splitlines()
    for i, line in enumerate(lines[:-1]):
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict) and row.get("source_id") and row.get("source_type") and not row.get("claim"):
            text = _wording(lines[i + 1])
            if text:
                records.append(text)
    return records


def evidence_changed(items: list[dict], history: list[dict], evidence_context: dict[str, dict]) -> bool:
    """Reopen only an actual change in host evidence for an otherwise identical proposal."""
    for i, item in enumerate(items):
        if item.get("type") != "fact":
            continue
        evidence = evidence_context.get(str(i), {})
        keys = investigation.origin_keys(item, evidence)
        previous = next(
            (c for h in reversed(history) for c in h.get("fact_checks", []) if c["item"] == i and c["claim_sha256"] == digest(item.get("result", ""))), None
        )
        if previous is not None and (
            keys != previous.get("origin_bindings", []) or ("origin_revision" in previous and previous["origin_revision"] != investigation.revision(evidence))
        ):
            return True
    return False


def context(items: list[dict], journal: str, peers: dict[str, list[dict]], evidence_context: dict[str, dict] | None = None) -> list[dict]:
    """Bind the owner-selected memory projection to the current item, never to its position in an older turn."""
    counts = Counter(_records(journal))
    output = []
    for i, item in enumerate(items):
        if item.get("type") != "fact":
            continue
        quote = item.get("evidence")
        key = _wording(quote) if isinstance(quote, str) else ""
        rows = peers.get(str(i), [])
        duplicate = bool(key and counts[key] > 1)
        projection = investigation.project(item, (evidence_context or {}).get(str(i), {}))
        output.append(dict(item=i, memory=rows, duplicate_only=duplicate, distinct_passages=len(counts), **projection))
    return output


def _review_progress(prior: list[dict], ctx: dict, findings: dict, final: bool) -> tuple[bool, bool, list[dict]]:
    """Compare support for this proposition with each outstanding objection, not journal size."""
    unresolved = False
    refreshed = False
    grounds = []
    for c in prior:
        if not c["needs_evidence"]:
            continue
        external = bool(set(ctx["origin_bindings"]).difference(c.get("origin_bindings", [])))
        concrete = investigation.adds_support(findings, c)
        if concrete and not final and "journal_size" in c:
            concrete = findings["anchor_span"][0] >= c["journal_size"]
        if final and (
            c.get("confidence") in ("disputed", "rejected") or c["assessment"] == "contradicted" or c["relation"] == "conflicts" or c.get("panel_issues")
        ):
            unresolved = True
        elif not (external or concrete):
            unresolved = True
        else:
            if c["relation"] == "conflicts" and c["compared"] == [p["pin"] for p in ctx["memory"]]:
                refreshed = True
            grounds.append(
                dict(
                    prior_basis=c.get("basis"),
                    reason="owner_observation" if external else "overlooked_detail" if final else "new_observation",
                    anchor_span=findings.get("anchor_span", []),
                )
            )
    if final and (not findings.get("grounded") and not ctx["verified_origins"] or any(c.get("panel_issues") for c in prior)):
        unresolved = True
    return unresolved, refreshed, grounds


def _refuted(row: dict, ctx: dict, prior: list[dict], findings: dict) -> bool:
    """A confirmed alternative and an explicit, new counter-observation must agree after an interview."""
    if (
        row.get("conclusion", {}).get("outcome") != "refuted"
        or not prior
        or ctx["verified_origins"]
        or row["assessment"] != "contradicted"
        or row["relation"] != "conflicts"
        or findings.get("h2") != "contradiction"
        or findings.get("h3") != "matched"
        or not findings.get("anchor_span")
    ):
        return False
    last = prior[-1]
    if last["relation"] != "conflicts" or not last["needs_evidence"] or "journal_size" not in last or findings["anchor_span"][0] < last["journal_size"]:
        return False
    index = row["conclusion"]["peer"]
    if not 0 <= index < len(ctx["memory"]):
        return False
    peer = ctx["memory"][index]
    return peer.get("status") == "confirmed" and peer["pin"] in last["compared"]


def assess(
    answer: dict, contexts: list[dict], items: list[dict], questions: list[dict], history: list[dict], *, journal: str = "", no_additional_input: bool = False
) -> list[dict]:
    """Validate every comparison and join credibility gaps into the existing, idempotent FA interview."""
    checks = answer.get("fact_checks")
    require(isinstance(checks, list) and len(checks) == len(contexts), "Return a fact_checks entry for every fact only.")
    records = []
    for row, ctx in zip(answer["fact_checks"], contexts, strict=True):
        i = ctx["item"]
        item = items[i]
        require(
            isinstance(row, dict)
            and set(row) - {"findings", "conclusion"} == {"item", "assessment", "relation", "compared", "support", "question"}
            and type(row["item"]) is int
            and row["item"] == i
            and row["assessment"] in _ASSESS
            and row["relation"] in _REL,
            "Invalid fact assessment or item index.",
        )
        peers = ctx["memory"]
        conclusion = row.get("conclusion", {})
        if "conclusion" in row:
            require(
                isinstance(conclusion, dict)
                and set(conclusion) == {"outcome", "basis", "peer"}
                and "findings" in row
                and conclusion["outcome"] in ("sufficient", "unresolved", "refuted")
                and type(conclusion["peer"]) is int
                and isinstance(conclusion["basis"], str)
                and 0 < len(conclusion["basis"].strip()) <= 1000,
                "Provide one concise evidence finding per fact.",
            )
        compared = row["compared"]
        require(
            isinstance(compared, list)
            and all(type(j) is int for j in compared)
            and sorted(compared) == list(range(len(peers)))
            and (row["relation"] == "none") == (not peers),
            "Compare every available memory index exactly once, using none only for an empty list.",
        )
        support = row["support"]
        prompt = row["question"]
        require(isinstance(support, str) and isinstance(prompt, str) and len(prompt) <= 1500, "Provide support and one bounded question.")
        claim = item.get("result", "")
        evidence = item.get("evidence", "")
        supported = bool(isinstance(evidence, str) and support.strip() and support == evidence and isinstance(claim, str))
        if row["assessment"] in ("reported", "corroborated"):
            require(supported, "Copy the complete evidence field exactly for a supported report or mark insufficient.")
        scope = fact_scope.assess(claim, support, journal or support) if supported else None
        mismatch = scope is not None and not scope.allowed
        siblings = tuple(c["evidence"] for n, c in enumerate(items) if n != i and isinstance(c.get("evidence"), str))
        findings = investigation.finding(row, ctx, item, journal, siblings=siblings)
        # A journal of attributed records needs an explicit link to the
        # observation. The short legacy verdict has no way to supply that
        # link. A second copy must never qualify as a distinct source.
        unbound = bool(ctx["distinct_passages"] and not findings and not ctx["verified_origins"])
        repeated = ctx["duplicate_only"] and not ctx["verified_origins"]
        if repeated and findings.get("grounded"):
            anchor = _wording(row["findings"]["anchor"])
            repeated = not any(p != _wording(str(evidence)) and anchor in p for p in _records(journal))
        conflict = row["relation"] == "conflicts"
        # A change in the FA's opinion or in the author's rhetoric alone is not new evidence.
        identity = digest(fact_binding.norm(str(claim)).rstrip(" .!?…"))
        prior = [c for h in history for c in h.get("fact_checks", []) if c["claim_sha256"] == digest(claim) or c.get("claim_identity") == identity]
        unresolved, refreshed, grounds = _review_progress(prior, ctx, findings, no_additional_input)
        need = (
            not supported
            or conclusion.get("outcome", "sufficient") != "sufficient"
            or mismatch
            or unbound
            or findings.get("needs_evidence", False)
            or repeated
            or unresolved
            or row["assessment"] in ("contradicted", "insufficient", "restated")
            or (conflict and not (refreshed and row["assessment"] == "corroborated"))
        )
        q = next((x for x in questions if x["item"] == i and x["field"] == "check"), None)
        if need or prompt.strip():
            message = prompt.strip() or (q["question"] if q else "")
            require(
                bool(message) or conflict or mismatch or bool(findings) or no_additional_input or (unbound and not prior),
                "Ask a specific question for the missing evidence, discrepancy or duplicate source in fact_checks.question.",
            )
            # A missing investigative question may be elicited separately after schema validation.
            if q is None and message:
                questions.append(
                    dict(
                        item=i,
                        field="check",
                        reason="inconsistent" if conflict or mismatch or row["assessment"] == "contradicted" else "unsupported",
                        question=message,
                    )
                )
            elif q is not None and q["reason"] != "negative":
                q["question"] = message
        gaps = [x for x in questions if x["item"] == i]
        held = bool(need or prompt.strip() or gaps)
        confidence = investigation.confidence(findings, row, ctx, held, mismatch, any(x["reason"] == "negative" for x in gaps))
        refuted = held and not no_additional_input and _refuted(row, ctx, prior, findings)
        if refuted:
            confidence = "rejected"
        if unresolved and confidence == "pending" and any(c.get("confidence") == "disputed" for c in prior):
            confidence = "disputed"
        for gap in gaps:
            require(
                not re.search(r"\b(?:[a-f0-9]{64}|(?:tsk|agn|art|brw)_[a-f0-9]{8,})\b", gap["question"], re.I)
                and not any(fact_binding.contains(p["value"], gap["question"]) and not fact_binding.contains(p["value"], str(claim)) for p in peers)
                and not any(fact_binding.contains(p["statement"], gap["question"]) for p in ctx["related"]),
                "Keep review questions independent of internal values and adjacent reports.",
            )
        records.append(
            dict(
                item=i,
                confidence=confidence,
                source_scope=scope.trace() if scope else {},
                findings=findings,
                verified_origins=ctx["verified_origins"],
                origin_bindings=ctx["origin_bindings"],
                origin_revision=ctx["origin_revision"],
                claim_sha256=digest(claim),
                claim_identity=identity,
                journal_size=len(journal),
                reconsideration=grounds,
                basis=digest([evidence, findings.get("detail_pins", []), ctx["origin_bindings"]]),
                assessment=row["assessment"],
                relation=row["relation"],
                compared=[p["pin"] for p in peers],
                support_sha256=digest(support),
                evidence_sha256=digest(evidence),
                distinct_passages=ctx["distinct_passages"],
                needs_evidence=bool(need or prompt.strip()),
                duplicate_only=ctx["duplicate_only"],
                disposition="refuted" if refuted else "hold" if held else "attributed",
                **({"conclusion": conclusion} if conclusion else {}),
            )
        )
    return records
