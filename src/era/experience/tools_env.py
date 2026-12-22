"""Read-only inputs and bounded output for an explicitly configured local harness.

Registration of an implementation does not grant a tool to an agent."""

from __future__ import annotations

from collections.abc import Callable
from html.parser import HTMLParser
import hashlib
import json
import re
from pathlib import Path

from ..foundation import config
from ..foundation.environment_io import atomic_output, fetch_public

MAX_READ_CHARS = 12000
MAX_FETCH_CHARS = 15000


def _is_within(p: Path, root: Path) -> bool:
    """Check directory containment using resolved path components."""
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


class _VisibleHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.fragments: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.hidden += 1
        self.fragments.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1
        self.fragments.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.fragments.append(data)


MAX_FETCH_BYTES = 2_000_000  # Streamed response body byte limit.


def web_fetch(url: str) -> str:
    """Read public HTTP(S), pinned IP/TLS hostname, no proxy, 45s total."""
    raw, enc, *media = fetch_public(url, timeout=45, max_bytes=MAX_FETCH_BYTES, include_media_type=True)
    text = raw.decode(enc, errors="replace")
    if not media or media[0] in {"text/html", "application/xhtml+xml"}:
        reader = _VisibleHTML()
        reader.feed(text)
        reader.close()
        text = "".join(reader.fragments)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_FETCH_CHARS]


def write_output(filename: str, content: str) -> str:
    """Write a single named output within the configured output directory."""
    p = atomic_output(config.OUTPUTS_DIR, filename, content.encode("utf-8"))
    return str(p)


# Local file reads restricted to allowed roots.


def file_read_roots() -> list[Path]:
    """Return the directories the file tools may read."""
    return config.FILE_READ_ROOTS


FILE_EXTS = {".md", ".txt", ".csv", ".json", ".tsv", ".log", ".py", ".html"}


def _safe_file_path(path: str) -> Path:
    """Resolve a file against allowed roots. AppData is restricted unless an owner selected a root inside it."""
    p = Path(path).resolve()
    in_appdata = any(part.lower() == "appdata" for part in p.parts)
    for root in file_read_roots():
        if _is_within(p, root):
            root_in_appdata = any(part.lower() == "appdata" for part in root.resolve().parts)
            if in_appdata and not root_in_appdata:
                raise PermissionError("Reading AppData requires an explicitly allowed root.")
            return p
    raise PermissionError(f"Read access is limited to: {[str(r) for r in file_read_roots()]}")


def files_list(path: str = "", pattern: str = "*", offset: int | None = 0, limit: int = 30, revision: str | None = None) -> list[dict] | dict:
    """List files within allowed roots. Omit offset to request a first page; explicitly pass None to request the full list. Validate each resolved match and reject parent traversal in the pattern."""
    if ".." in pattern.replace("\\", "/").split("/"):
        raise PermissionError("'..' is not allowed in a pattern")
    base = _safe_file_path(path) if path else file_read_roots()[0]
    if not base.is_dir():
        raise NotADirectoryError(str(base))
    paged = offset is not None
    if paged and (type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 80):
        raise ValueError("invalid_listing_range")
    start = offset if offset is not None else 0
    if start and revision is None:
        raise ValueError("directory_revision_required: restart at offset 0")
    out = []
    seen = 0
    digest = hashlib.sha256()
    for p in sorted(base.glob(pattern), key=lambda item: item.as_posix()):
        try:
            p = _safe_file_path(str(p))  # The resolved result must stay within the allowed roots.
        except PermissionError:
            continue
        entry = {"path": str(p), "dir": p.is_dir(), "size": p.stat().st_size if p.is_file() else None}
        if paged:
            digest.update(json.dumps(entry, ensure_ascii=True, separators=(",", ":")).encode() + b"\n")
        if not paged or start <= seen < start + limit:
            out.append(entry)
        seen += 1
    if paged:
        current = digest.hexdigest()
        if revision is not None and revision != current:
            raise ValueError("directory_revision_changed: restart at offset 0")
        more = seen > start + limit
        return {"entries": out, "offset": start, "complete": not more, "revision": current, "next_offset": start + len(out) if more else None}
    return out


def files_read(path: str, offset: int | None = None, limit: int = 4000, revision: str | None = None) -> str | dict:
    """Read a text file as a bounded preview or as a page bound to a specific revision."""
    p = _safe_file_path(path)
    if not p.is_file() or p.suffix.lower() not in FILE_EXTS:
        raise FileNotFoundError(f"File missing or file type not permitted: {path}")
    if type(offset) is int and offset > 0 and revision is None:
        raise ValueError("file_revision_required: restart at offset 0")
    raw = p.read_bytes()
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if offset is None:
        return text[:MAX_READ_CHARS]
    current = hashlib.sha256(raw).hexdigest()
    if revision is not None and revision != current:
        raise ValueError("file_revision_changed: restart at offset 0")
    if type(offset) is not int or not 0 <= offset <= len(text) or type(limit) is not int or not 1 <= limit <= 4000:
        raise ValueError("invalid_file_read_range")
    end = min(offset + limit, len(text))
    return {
        "text": text[offset:end],
        "offset": offset,
        "total_chars": len(text),
        "revision": current,
        "complete": end == len(text),
        "next_offset": end if end < len(text) else None,
    }


TOOL_IMPLS: dict[str, Callable[..., str | dict | list[dict]]] = {
    "web_fetch": web_fetch,
    "write_output": write_output,
    "files_list": files_list,
    "files_read": files_read,
}

TOOL_SPECS = {
    "web_fetch": "web_fetch(url) -> page text without markup.",
    "write_output": "write_output(filename, content) -> path. This is the only write tool; it writes inside era-outputs.",
    "files_list": "files_list(path, pattern='*', offset=0, limit=30, revision=...) -> page. Continue with next_offset and revision.",
    "files_read": "files_read(path, offset=0, limit=4000, revision=...) -> page. Continue with next_offset and revision.",
}
