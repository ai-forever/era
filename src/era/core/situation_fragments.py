"""Bind evidence to positions in one version of one task's source instruction."""

from __future__ import annotations

from collections.abc import Iterator
from hashlib import sha256
from itertools import chain
import re

from .situation_schema import SituationEncodingError


def literal_positions(label: str, text: str) -> list[tuple[int, int]]:
    """Find all whole-word occurrences, tracking offsets through case folding and whitespace."""
    words = label.casefold().split()
    if not words or len(label) > 240:
        return []
    pattern = r"(?=(?<!\w)(" + r"\s+".join(map(re.escape, words)) + r")(?!\w))"
    index = [i for i, char in enumerate(text) for _ in char.casefold()]
    return [(index[m.start(1)], index[m.end(1) - 1] + 1) for m in re.finditer(pattern, text.casefold())]


_BREAK = re.compile(r"""[\r\n]+|(?<=[.!?;。！？；])(?<!\be\.g\.)(?<!\bi\.e\.)["'”’»)\]]*(?=\s|$)""", re.I)
_MAX_QUOTE = 2000
SPAN_FIELDS = frozenset({"fragment_id", "start", "end", "source_quote"})
MATCH_FIELDS = frozenset({"occurrence", "match_start", "match_end"})
DUAL_POLICY = "independent-instruction-v1"
CLAIM_POLICY = "instruction-clause-v5"


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _fragment_id(scope_hash: str, task_hash: str, start: int, end: int, quote: str) -> str:
    payload = f"{scope_hash}:{task_hash}:{start}:{end}:{_digest(quote)}"
    return "f" + _digest(payload)[:24]


def _spans(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    for boundary in chain((m.end() for m in _BREAK.finditer(text)), (len(text),)):
        while start < boundary:
            while start < boundary and text[start].isspace():
                start += 1
            end = min(start + _MAX_QUOTE, boundary)
            if end < boundary:
                # Prefer a word boundary. Unbroken tokens can span several fragments.
                split = text.rfind(" ", start, end)
                if split > start:
                    end = split
            stop = end
            while stop > start and text[stop - 1].isspace():
                stop -= 1
            if stop > start:
                yield start, stop
            start = end


def exact_fragment(text: str, start: int, end: int) -> bool:
    """Check that the range was issuable, not just a substring of the source."""
    return (start, end) in _spans(text)


class TaskFragments:
    """Issue and resolve deterministic references with Python Unicode code-point offsets."""

    def __init__(self, task_text: str, task_scope: str) -> None:
        if not isinstance(task_scope, str) or not task_scope.strip():
            raise SituationEncodingError("missing_task_scope")
        if not isinstance(task_text, str) or not task_text.strip():
            raise SituationEncodingError("missing_task_source")
        self.task_text = task_text
        self.scope_sha256 = _digest(task_scope)
        self.task_sha256 = _digest(task_text)
        self._positions: dict[str, tuple[int, int]] = {}
        for start, end in _spans(task_text):
            fid = _fragment_id(self.scope_sha256, self.task_sha256, start, end, task_text[start:end])
            if fid in self._positions:
                raise SituationEncodingError("ambiguous_situation_fragment")
            self._positions[fid] = (start, end)

    @property
    def items(self) -> list[dict[str, str]]:
        """Return the references the encoder can use in this task."""
        return [{"fragment_id": fid, "text": self.task_text[a:b]} for fid, (a, b) in self._positions.items()]

    def resolve(self, fragment_id: object) -> dict:
        """Read a quote and its exact bounds from the original text."""
        if not isinstance(fragment_id, str) or fragment_id not in self._positions:
            raise SituationEncodingError("unknown_situation_fragment")
        start, end = self._positions[fragment_id]
        return {"fragment_id": fragment_id, "start": start, "end": end, "source_quote": self.task_text[start:end]}

    def constraint_span(self, label: str, reference: object) -> dict:
        """Resolve the selected occurrence of a required claim in the original instruction."""
        if not isinstance(reference, str):
            raise SituationEncodingError("unknown_situation_fragment")
        fid, sep, ordinal = reference.partition("@")
        span = self.resolve(fid)
        text = span["source_quote"]
        positions = literal_positions(label, text)
        if len(positions) > 1 and not sep:
            raise SituationEncodingError("ambiguous_constraint_occurrence")
        if sep and not re.fullmatch(r"[1-9][0-9]{0,3}", ordinal):
            raise SituationEncodingError("unknown_constraint_occurrence")
        choice = int(ordinal) if sep else 1
        if choice > len(positions):
            raise SituationEncodingError("unknown_constraint_occurrence" if sep else "constraint_not_in_fragment")
        a, b = positions[choice - 1]
        return {**span, "occurrence": choice, "match_start": span["start"] + a, "match_end": span["start"] + b}

    def standalone_modifier(self, action: str, claim: dict) -> bool:
        """Only bridge an older unlinked response for an entire adjacent constraint, never a partial quotation."""
        spans = list(self._positions)
        if spans.index(claim["fragment_id"]) != spans.index(action) + 1:
            return False
        left, right = claim["match_start"], claim["match_end"]
        return left == claim["start"] and not self.task_text[right : claim["end"]].strip(" \t\r\n.!?;。！？；")


def valid_span(row: dict, proof: object) -> bool:
    """Check a stored witness against its source and scope identifiers."""
    quote, start, end = row.get("source_quote"), row.get("start"), row.get("end")
    if not isinstance(proof, dict) or not isinstance(quote, str) or not quote.strip() or len(quote) > _MAX_QUOTE:
        return False
    if type(start) is not int or type(end) is not int or start < 0 or end - start != len(quote):
        return False
    scope_hash, task_hash = proof.get("scope_sha256"), proof.get("task_sha256")
    if not isinstance(scope_hash, str) or not isinstance(task_hash, str):
        return False
    if not re.fullmatch(r"[a-f0-9]{64}", scope_hash) or not re.fullmatch(r"[a-f0-9]{64}", task_hash):
        return False
    return row.get("fragment_id") == _fragment_id(scope_hash, task_hash, start, end, quote)


def valid_constraint_span(row: dict, proof: dict) -> bool:
    """Revalidate both the binding and the recorded literal constraint on readback."""
    constraint = row.get("constraint")
    if not isinstance(constraint, str) or not valid_span(row, proof) or any(type(row.get(k)) is not int for k in MATCH_FIELDS):
        return False
    if proof.get("claim_policy") not in (CLAIM_POLICY, DUAL_POLICY):
        return False
    positions = literal_positions(constraint, row["source_quote"])
    choice = row["occurrence"]
    if not 1 <= choice <= len(positions):
        return False
    a, b = positions[choice - 1]
    return row["match_start"] == row["start"] + a and row["match_end"] == row["start"] + b


def valid_conflict_evidence(proof: dict, conflicts: dict) -> bool:
    """Require one task fragment and one card-side quotation per versioned exclusion."""
    rows = proof.get("source_conflict_evidence", [])
    if not isinstance(rows, list) or len(rows) != len(conflicts):
        return False
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"artifact_id", "version", "required_source_quote"} | SPAN_FIELDS:
            return False
        aid, version, required = row["artifact_id"], row["version"], row["required_source_quote"]
        if (
            not isinstance(aid, str)
            or aid in seen
            or type(version) is not int
            or conflicts.get(aid) != version
            or not isinstance(required, str)
            or not required.strip()
            or len(required) > 240
            or not valid_span(row, proof)
        ):
            return False
        seen.add(aid)
    return True
