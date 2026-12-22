"""Resolution of evidence references against the sources captured for one task."""

from __future__ import annotations
from collections.abc import Iterator

import hashlib
import json
import re

from .practice_core import InvalidApplicationReport, canonical


def _evidence_fields(report: dict) -> Iterator[tuple[str, dict]]:
    for index, item in enumerate(report["evidence"]):
        yield f"evidence[{index}]", item
    for group in ("pre_observations", "post_observations"):
        for index, observation in enumerate(report[group]):
            for n, item in enumerate(observation["evidence"]):
                yield f"{group}[{index}].evidence[{n}]", item


def entry_texts(entry: object) -> list[str]:
    """The texts in which an excerpt may be found: the canonical JSON of an entry and its decoded strings.

    The canonical form escapes quotes and line breaks, so a quote copied from a tool's output would never match it.
    """
    canonical_text = entry if isinstance(entry, str) else canonical(entry)
    texts = [canonical_text]
    if not isinstance(entry, str):
        decoded = "\n".join(_strings(entry))
        if decoded and decoded != canonical_text:
            texts.append(decoded)
    return texts


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


class _EvidenceSources:
    """Exact excerpts in already captured inputs. Never read a path or URL here."""

    def __init__(self, captured: dict | list | str | int | float | bool | None, files: dict | None = None, repository: dict | None = None) -> None:
        self.text = captured if isinstance(captured, str) else canonical(captured)
        try:
            parsed = json.loads(self.text) if isinstance(captured, str) else captured
        except ValueError:
            parsed = None
        self.entries = parsed if isinstance(parsed, list) else self.text.splitlines()
        self.decoded = "\n".join(entry_texts(e)[-1] for e in self.entries)
        self.files: dict[str, list[tuple[str, int | None, bool, str | None]]] = {}
        for index, event in enumerate(self.entries, 1):
            if not isinstance(event, dict) or event.get("error") or event.get("error_type"):
                continue
            if (
                event.get("event") == "tool_result"
                and event.get("tool_name") == "files_read"
                and event.get("status") == "completed"
                and event.get("exit_code", 0) == 0
            ):
                args, content = event.get("arguments"), event.get("output")
            elif event.get("kind") == "tool" and event.get("tool") == "files_read":
                args, content = event.get("args"), event.get("observation")
            else:
                continue
            if isinstance(args, dict):
                self._add_file(args.get("path"), content, index, event.get("redacted", False), event.get("source_revision") or args.get("revision"))
        for source in (files or {}, repository or {}):
            if source.get("status") == "captured":
                for item in source.get("files", []):
                    self._add_file(item.get("path"), item.get("content_utf8"), None, item.get("redacted", False))

    def _add_file(self, path: str | None, content: str | None, index: int | None, redacted: bool, revision: str | None = None) -> None:
        if isinstance(path, str) and path and isinstance(content, str):
            self.files.setdefault(path, []).append((content, index, redacted, revision))

    def find(self, ref: str, excerpt: str) -> tuple[str | None, list[int]]:
        if ref.startswith("file:"):
            matches = [(s, i, rev) for s, i, redacted, rev in self.files.get(ref[5:], ()) if excerpt in s and not (redacted and "[redacted]" in excerpt)]
            if not matches or len({s for s, _, _ in matches}) != 1 or len({rev for _, _, rev in matches if isinstance(rev, str)}) > 1:
                return None, []
            return matches[0][0], [i for _, i, _ in matches if i is not None]
        sources = [self.text, self.decoded] if ref == "journal" else []
        if re.fullmatch(r"journal:[1-9][0-9]*", ref):
            index = int(ref[8:]) - 1
            if index < len(self.entries):
                sources = entry_texts(self.entries[index])
        return next((s for s in sources if excerpt in s), None), []


def _check_evidence_refs(report: dict, sources: _EvidenceSources | None = None) -> None:
    for path, item in _evidence_fields(report):
        ref = item["ref"]
        if not (re.fullmatch(r"journal(?::[1-9][0-9]*)?", ref) or (ref.startswith("file:") and ref[5:].strip() and not any(ord(c) < 32 for c in ref))):
            raise InvalidApplicationReport(
                path + ".ref",
                "unsupported_evidence_ref",
                "Use journal, journal:N or file:<captured path> with an exact excerpt. Put public URLs in the task result as bibliography.",
            )
        if sources is not None and sources.find(ref, item["excerpt"])[0] is None:
            raise InvalidApplicationReport(
                path + ".excerpt",
                "evidence_not_in_capture",
                "Cite an excerpt copied exactly from a tool result or file read that the host captured for this task, including its quotes and line breaks. For multiple file versions use journal:N for the exact read.",
            )


def resolve_evidence(report: dict, captured: str | list[dict], files: dict | None = None, repository: dict | None = None) -> dict:
    """Resolution confirms a matching excerpt, not a successful application."""
    sources = _EvidenceSources(captured, files, repository)
    found, unresolved = [], []
    hashes = {}
    for _, item in _evidence_fields(report):
        ref, excerpt = item["ref"], item["excerpt"]
        source, indexes = sources.find(ref, excerpt)
        if source is None:
            unresolved.append(ref)
        else:
            if source not in hashes:
                hashes[source] = hashlib.sha256(source.encode()).hexdigest()
            match = {"ref": ref, "excerpt": excerpt, "source_sha256": hashes[source]}
            if indexes:
                match["journal_indexes"] = indexes
            found.append(match)
    return {"resolved": found, "unresolved_refs": sorted(set(unresolved)), "complete": bool(found) and not unresolved}
