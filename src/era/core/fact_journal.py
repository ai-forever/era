"""Document-local checks shared by the intake, final FA and read paths.

A pass means that no local veto was established. It grants no support,
eligibility or independent evidence. The original source remains immutable.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from collections.abc import Iterator

from . import fact_binding, fact_passage

POLICY = "fact-source-scope-v2"


@dataclass(frozen=True)
class ScopeDecision:
    allowed: bool
    reason: str
    span: tuple[int, int] | None = None

    def trace(self) -> dict:
        """Owner-only diagnostics. Never include the source text or inferred values."""
        return dict(policy=POLICY, reason=self.reason, span=list(self.span) if self.span else [])


# The left side keeps subject, property, scope and period. No stemming of names,
# unit conversions or ranking of unrelated issue numbers.
_LINK = re.compile(
    r"\s+(?:is|are|was|were|equals?|был[оаи]?|рав(?:ен|на|но|ны)|составля(?:ет|ют|л[оаи]?))"
    r"(?:\s+(?:(?:reported|recorded|listed|given|measured|entered|shown|stated)\s+as|указан[оа]?\s+как))?\s+"
    r"|\s+(?:weighs?|weighed|весит|весил[оа]?)\s+|\s*=\s*|:\s+|\s+[—–]\s+",
    re.I,
)
_REJECT = re.compile(
    r"\b(?:withdraw\w*|void(?:ed)?|revok\w*|retract\w*|cancelled|canceled|denied|supersed\w*|"
    r"invalid(?:ated)?|incorrect|untrue|no longer|отозв\w*|аннулир\w*|опроверг\w*|отмен\w*|неверн\w*)\b",
    re.I,
)
_CORRECTION = re.compile(r"\b(?:correction|corrected|erratum|amendment|replaced|поправк\w*|исправлен\w*|замен[ёе]н\w*|заменил[иао]?)\b", re.I)
_REVISION = re.compile(r"^(?:correction|corrected|erratum|amendment|поправка|исправление)\s*[:—-]\s*", re.I)
_REF = re.compile(r"[#№]\s*([\w-]+)")
_ENTRY = re.compile(r"(?:(?P<scope>[\w-]+)\s+)?[#№]\s*(?P<ref>[\w-]+)\s*[:=]\s*(?P<value>[^,;\r\n]+)")
_BREAK = re.compile(r"(?<=[.!?])\s+|[;\r\n\u0085\u2028\u2029]+|\Z")
_NUM = re.compile(r"[-+−]?\d+(?:[.,]\d+)*")
_ENTITY = re.compile(r"\b(?:for|of|для)\s+([\w-]+)$")
_KEY = re.compile(r"^(?:the |a |an )?[\w-]+(?:\s+[\w-]+){0,5}$")
_NONSPECIFIC = re.compile(r"\b(?:it|this|that|former|latter|same|above|previous|all|both|everything|это|предыдущ\w*|всё|все)\b", re.I)


def _literal(s: str) -> str:
    return s.strip().rstrip(".!?").strip()


def _typed(value: str) -> str:
    # Preserve signs, units, leading zeros and the case of mixed identifiers.
    value = " ".join(_literal(value).split())
    if any(c.isdigit() for c in value):
        return value.replace("−", "-")
    return fact_binding.norm(value)


def _slot(part: str) -> tuple[str, str]:
    text = _REVISION.sub("", _literal(part))
    links = list(_LINK.finditer(text))
    if not links:
        return "", ""
    link = links[-1]
    return fact_binding.norm(text[: link.start()]), _typed(text[link.end() :])


def numeric_conflict(claim: str, citation: str) -> bool:
    """Compare numeric literals when every other token is unchanged."""
    left, right = (fact_binding.norm(_literal(s)).replace("−", "-") for s in (claim, citation))
    return _NUM.sub("#", left) == _NUM.sub("#", right) and _NUM.findall(left) != _NUM.findall(right)


def _parts(document: str, start: int) -> Iterator[tuple[str, tuple[int, int]]]:
    """Visit all source clauses. Structured report annotations are not observations."""
    pos = start
    for line in document.splitlines(keepends=True):
        base, pos = pos, pos + len(line)
        if line.lstrip().startswith("{"):
            try:
                fields = json.loads(line)
            except (ValueError, RecursionError):
                fields = None
            if isinstance(fields, dict) and fields and fields.keys() <= {"goal", "when", "action", "check", "limits"}:
                continue
        left = 0
        for match in _BREAK.finditer(line):
            raw = line[left : match.start()]
            clause = raw.strip()
            if clause:
                # The span must slice out exactly the clause in the unmodified journal.
                begin = base + left + len(raw) - len(raw.lstrip())
                yield clause, (begin, begin + len(clause))
            left = match.end()


def _different_object(target: str, key: str, other_key: str) -> bool:
    """Only exempt a negation with an explicit, different named owner."""
    if not other_key or _NONSPECIFIC.search(other_key):
        return False
    owner = _ENTITY.search(other_key)
    if owner:
        # A bare generic name in a target phrase or a reference to the same
        # person must not exempt a withdrawal.
        return not fact_binding.contains(owner[1], target)
    if key and _KEY.fullmatch(other_key) and _KEY.fullmatch(key):
        a, b = key.split(), other_key.split()
        return len(a) == len(b) >= 2 and a[:-1] == b[:-1] and a[-1] != b[-1] and not fact_binding.contains(b[-1], target)
    return False


def _referenced(target: str, value: str, rows: list[tuple[str, tuple[int, int]]], removed: set[str]) -> str:
    """Bind #refs to an explicit subject or a unique scoped value in an enumerated register."""
    refs = set(_REF.findall(target))
    if refs:
        return "withdrawn" if refs & removed else "unrelated"
    entries: dict[str, tuple[str, str]] = {}
    for sentence, _ in rows:
        for record in _ENTRY.finditer(_literal(sentence)):
            item = (fact_binding.norm(record["scope"] or ""), _typed(record["value"]))
            if entries.setdefault(record["ref"], item) != item:
                return "ambiguous_reference"
    if not value or not removed <= entries.keys():
        return "ambiguous_reference"
    linked = {ref for ref, (scope, val) in entries.items() if val == value and (not scope or fact_binding.contains(scope, target))}
    if len(linked) != 1:
        return "ambiguous_reference"
    return "withdrawn" if linked & removed else "unrelated"


# A directed correction ties two exact literals to a named subject in the
# existing source. Do not select a value by order of appearance or by rank.
_LITERAL = r"[-+−]?[\w-]+(?:[.,]\d+)?"
_PREVIOUS = r"(?:previous|prior|former|old|original|preliminary|draft|initial|прежн\w*|предварительн\w*|исходн\w*)"
_PREFIX = r"(?:(?:the|a|an)\s+)?(?P<actor>[\w-]+(?:\s+[\w-]+){0,7})\s+"
_OLD = rf"(?:(?:the\s+)?{_PREVIOUS}\s+)?(?P<old>{_LITERAL})"
_NEW = rf"(?P<new>{_LITERAL})"
_REPLACEMENTS = (
    re.compile(_PREFIX + r"(?:replaced|заменил[аио]?)\s+" + _OLD + r"\s+(?:with|by|на)\s+" + _NEW, re.I),
    re.compile(_OLD + r"\s+(?:was replaced (?:by|with)|(?:был[оаи]? )?замен[ёе]н[аоы]? на)\s+" + _NEW, re.I),
    re.compile(_NEW + r"\s+(?:replaced|заменил[аио]?)\s+" + _OLD, re.I),
)
_FRAME = re.compile(
    r"\b(?:the|a|an|in|on|at|was|were|is|as|for|from|of|to|by|recorded|reported|listed|entered|showed|gave|"
    r"final|current|updated|revised|amended|new|исправленн\w*|нов\w*|итогов\w*|был[аои]?|для|в|на|" + _PREVIOUS + r")\b",
    re.I,
)


def _anchors(text: str) -> set[str]:
    return set(re.findall(r"[\w-]+", _FRAME.sub(" ", fact_binding.norm(text))))


def _replacement(
    edge: re.Match[str],
    position: tuple[int, int],
    key: str,
    value: str,
    span: tuple[int, int],
    rows: list[tuple[str, tuple[int, int]]],
    matches: list[tuple[str, tuple[int, int]]],
) -> ScopeDecision:
    """Only accept an already quoted successor corroborated by a directed change.

    A naked 'A was replaced by B' does not bind B to a property. Require
    the current assignment in the citation and a matching predecessor in
    the same record. Never resolve competing successors or a broken chain.
    """
    hold = ScopeDecision(False, "unresolved_correction", position)
    if not key or not value:
        return hold
    old, new = _typed(edge["old"]), _typed(edge["new"])
    if old == new or new != value:
        return ScopeDecision(False, "superseded" if old == value and old != new else "unresolved_correction", position)
    if not any(v == new and span[0] <= p[0] and p[1] <= span[1] + 1 for v, p in matches):
        return hold
    if any(v != new and (v != old or p[0] >= position[0]) for v, p in matches):
        return ScopeDecision(False, "conflicting_values", position)
    actor = _anchors(edge.groupdict().get("actor") or "")
    scope = _anchors(key)
    if not actor <= scope:
        return hold
    # Prefer an identical property frame. Otherwise bind the original value
    # through an explicit document label and its remaining entity anchors.
    if any(v == old for v, _ in matches):
        return ScopeDecision(True, "replacement", position)
    if not actor:
        return hold
    predecessors = []
    for part, offsets in rows:
        if offsets[0] >= position[0] or not fact_binding.contains(old, part):
            continue
        anchors = _anchors(part) - {fact_binding.norm(old)}
        if not actor <= anchors:
            continue
        if not anchors <= scope or not anchors - actor:
            return hold
        if re.search(r"(?<!\w)" + re.escape(old) + r"(?!\w)", part, flags=0 if any(ch.isdigit() for ch in old) else re.I):
            predecessors.append(offsets)
    if len(predecessors) != 1:
        return hold
    return ScopeDecision(True, "replacement", position)


def assess(statement: str, quote: str, journal: str, *, claim: dict | None = None, span: tuple[int, int] | None = None) -> ScopeDecision:
    """Check one claim against the entire cited record, with source-relative offsets.

    Before typing, the FA supplies only a statement and a quote. On reading,
    the owner also supplies its independently validated claim and exact span.
    Unrecognized paraphrases still need normal semantic and origin review.
    """
    if not statement.strip() or not quote.strip():
        return ScopeDecision(False, "missing_binding")
    if span is None:
        quote = quote.strip()
        i = journal.find(quote)
        span = i, i + len(quote)
    if span[0] < 0 or span[1] > len(journal) or journal[slice(*span)] != quote:
        return ScopeDecision(False, "citation_mismatch")
    left, right = fact_passage.record_span(journal, span)
    if fact_passage.contains_header(quote):
        return ScopeDecision(False, "cross_record", span)

    if numeric_conflict(statement, quote):
        return ScopeDecision(False, "numeric_conflict", span)
    target = fact_binding.norm(_literal(statement))
    if fact_binding.explicit_denial(target) or _REJECT.search(target):
        # A negative observation may remain available for contradiction checks.
        # It is never a positive answer to a read.
        literal = target == fact_binding.norm(_literal(quote)) and (claim is None or claim.get("polarity") == "negative")
        return ScopeDecision(literal, "negative" if literal else "polarity", span)

    key, value = _slot(statement)
    witness = str((claim or {}).get("value", "")).strip()
    if witness and not fact_binding.contains(witness, quote):
        return ScopeDecision(False, "missing_claim_value", span)
    rows = list(_parts(journal[left:right], left))
    matches = []
    revisions = []
    changes: list[tuple[re.Match[str], tuple[int, int]]] = []
    denied = []
    removed = set()
    same_value_elsewhere = None
    for part, position in rows:
        other_key, other_value = _slot(part)
        exact = bool(key and key == other_key)
        if _REJECT.search(part) or fact_binding.explicit_denial(part):
            ids = set(_REF.findall(part))
            if ids and _REJECT.search(part) and len(_REJECT.findall(part)) == 1 and not re.search(r"\b(?:not|never|no|не|нет)\b", part, re.I):
                removed.update(ids)
            elif not _different_object(target, key, other_key):
                return ScopeDecision(False, "withdrawn" if _REJECT.search(part) else "polarity", position)
            denied.append(position)
            continue
        if _CORRECTION.search(part):
            edge = next((m for pattern in _REPLACEMENTS if (m := pattern.fullmatch(_literal(part)))), None)
            if edge:
                changes.append((edge, position))
            elif exact and _REVISION.match(part):
                revisions.append((other_value, position))
            elif not _different_object(target, key, other_key):
                return ScopeDecision(False, "unresolved_correction", position)
            continue
        if exact:
            matches.append((other_value, position))
        elif key and other_key and value == other_value and position[0] < span[1] and span[0] < position[1]:
            names, others = key.split(), other_key.split()
            if len(names) == len(others) and sum(a != b for a, b in zip(names, others, strict=True)) == 1:
                same_value_elsewhere = position
    if removed:
        ref = _referenced(statement, value or _typed(witness), rows, removed)
        if ref != "unrelated":
            return ScopeDecision(False, ref, denied[0])
    if changes:
        if revisions or len(changes) != 1:
            return ScopeDecision(False, "conflicting_revisions", changes[0][1])
        edge, position = changes[0]
        return _replacement(edge, position, key, value, span, rows, matches)
    if revisions:
        if len(set(v for v, _ in revisions)) != 1:
            return ScopeDecision(False, "conflicting_revisions", revisions[0][1])
        new, pos = revisions[0]
        if new != value:
            return ScopeDecision(False, "superseded", pos)
        # A stale quote cannot be reused as the proof of its replacement.
        if not (span[0] <= pos[0] and pos[1] <= span[1] + 1):
            return ScopeDecision(False, "missing_revision", pos)
        if any(position[0] > pos[0] and v != value for v, position in matches):
            return ScopeDecision(False, "conflicting_values", pos)
        return ScopeDecision(True, "correction", pos)
    for candidate, position in matches:
        if candidate != value:
            return ScopeDecision(False, "conflicting_values", position)
    if same_value_elsewhere and not any(pos[0] < span[1] and span[0] < pos[1] for v, pos in matches):
        return ScopeDecision(False, "different_scope", same_value_elsewhere)
    if value and not fact_binding.contains(value, quote.replace("−", "-")):
        return ScopeDecision(False, "missing_value", span)
    if denied:
        # Positive evidence must remain after excising unrelated negatives.
        if not any(
            (fact_binding.norm(_literal(part)) == target or (key and _slot(part) == (key, value))) and pos[0] < span[1] and span[0] < pos[1]
            for part, pos in rows
        ):
            return ScopeDecision(False, "unresolved_denial", denied[0])
        return ScopeDecision(True, "other_scope", denied[0])
    return ScopeDecision(True, "consistent" if matches else "requires_review", span)
