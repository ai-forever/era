"""Find a qualification in the same journal record, independently of physical line endings."""

from __future__ import annotations

import json
import re

_HEADER = re.compile(r"(?m)^[ \t]*(?:\{[^\r\n]*\}|\[[\w.-]+ [\w.-]+\])")
_CUE = re.compile(
    r"(?<!\w)(?:correction|corrected|erratum|amendment|clarification|instead|actually|incorrect|"
    r"retract\w*|withdraw\w*|supersed\w*|cancel\w*|denied|false|untrue|mistaken|only if|unless|"
    r"not (?:true|confirmed|accurate|valid|correct)|no longer|"
    r"поправк\w*|исправлен\w*|уточнени\w*|уточня\w*|опроверг\w*|неверн\w*|отозв\w*|отмен\w*|"
    r"ошибочн\w*|на самом деле|вместо|не подтвержд\w*|только если)(?!\w)",
    re.I,
)


def _source(header: str) -> bool:
    if header.startswith("["):
        return True
    try:
        row = json.loads(header)
    except (ValueError, RecursionError):
        return False
    return isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k].strip() for k in ("source_id", "source_type"))


def contains_header(text: str) -> bool:
    """A quotation must not cross a source boundary."""
    return any(_source(match[0].strip()) for match in _HEADER.finditer(text))


def record_span(journal: str, span: tuple[int, int]) -> tuple[int, int]:
    """Get the entire cited record. Offsets refer to the unmodified donor journal."""
    start, end = span
    left, right = 0, len(journal)
    for match in _HEADER.finditer(journal):
        if not _source(match.group().strip()):
            continue
        if match.end() <= start:
            left = match.end()
        elif match.start() >= end:
            right = match.start()
            break
    return left, right


def qualification(journal: str, span: tuple[int, int]) -> str:
    """Return bounded relevant clauses for internal review only. Never return the whole donor journal."""
    start, end = span
    left, right = record_span(journal, span)
    notes = []
    for side, part in (("before", journal[left:start]), ("after", journal[end:right])):
        # Keep the original quote and offsets intact. Newlines do not close a source.
        for clause in re.split(r"(?<=[.!?])\s+|[\r\n\u0085\u2028\u2029]+", part):
            if clause.lstrip().startswith("{"):
                continue
            cue = _CUE.search(clause)
            if cue:
                notes.append(side + ": " + clause[max(0, cue.start() - 96) : cue.end() + 192].strip())
                if len(notes) == 4:
                    return "\n".join(notes)
    return "\n".join(notes)
