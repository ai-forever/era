"""Candidate lexical search over ``artifacts`` using Postgres full-text search.

Replaces the former SQLite FTS5 external-content index. The generated
``search_vector`` column (defined in the ``core`` schema migration) stays in
sync automatically — there are no sidecar tables or sync triggers to manage
here, unlike FTS5. Postgres always has full-text search built in, so there is
no "module unavailable" fallback mode to report; ``available`` is always true.
"""

from __future__ import annotations

import re
from collections.abc import Callable
import unicodedata
from typing import Any

from .pg import PgConnection

FTS_SCHEMA_VERSION = 3


def _tokens(text: str) -> set[str]:
    folded = unicodedata.normalize("NFC", text.casefold())
    return {word for word in re.findall(r"[^\W_]+", folded) if len(word) >= 2}


def status(c: PgConnection) -> dict[str, Any]:
    """Observable state of the reserve-path candidate index."""
    artifacts = c.execute("SELECT COUNT(*) FROM artifacts").required_row()[0]
    documents = c.execute("SELECT COUNT(*) FROM artifacts WHERE search_vector IS NOT NULL").required_row()[0]
    return {
        "available": True,
        "schema": FTS_SCHEMA_VERSION,
        "documents": documents,
        "artifacts": artifacts,
        "synchronized": documents == artifacts,
        "error": "",
    }


def candidates(
    c: PgConnection,
    query: str,
    *,
    class_key: str = "",
    exclude_class: str = "",
    kinds: tuple | list = (),
    statuses: tuple | list = (),
    limit: int = 256,
    eligible: Callable[[dict], bool] | None = None,
) -> list[dict]:
    """Return a bounded lexical candidate pool, best match first."""
    tokens = _tokens(query)
    if not tokens:
        return []
    # C and Unicode PostgreSQL locales do not tokenize non-ASCII text alike.
    # Bypass the old generated vector for Unicode or long expressions; the
    # fallback folds both sides identically without relying on an index rebuild.
    portable = len(tokens) > 128 or any(not t.isascii() or len(t) > 1024 for t in tokens)
    tsquery = " | ".join(sorted(tokens))
    where = ["retired=0"]
    params: list[Any] = []
    if not portable:
        where.append("search_vector @@ to_tsquery('simple', ?)")
        params.append(tsquery)
    if class_key:
        where.append("class_key=?")
        params.append(class_key)
    if exclude_class:
        where.append("class_key!=?")
        params.append(exclude_class)
    if kinds:
        where.append("kind IN (" + ",".join("?" * len(kinds)) + ")")
        params.extend(kinds)
    if statuses:
        where.append("status IN (" + ",".join("?" * len(statuses)) + ")")
        params.extend(statuses)
    limit = max(1, int(limit))
    pool: list[tuple[int, str, dict]] = []
    if portable:
        # Keep bounded memory even on a large graph. Seek by id in the caller's snapshot.
        cursor = ""
        while True:
            page = c.execute("SELECT * FROM artifacts WHERE " + " AND ".join(where) + " AND id>? ORDER BY id LIMIT 256", [*params, cursor]).fetchall()
            for item in page:
                row = dict(item)
                cursor = row["id"]
                row.pop("search_vector", None)
                overlap = len(tokens & _tokens((row.get("title") or "") + " " + (row.get("body") or "")))
                if overlap and (eligible is None or eligible(row)):
                    pool.append((-overlap, cursor, row))
            pool = sorted(pool)[:limit]
            if len(page) < 256:
                return [entry[2] for entry in pool]
    sql = (
        "SELECT *, ts_rank(search_vector, to_tsquery('simple', ?)) AS rank FROM artifacts WHERE "
        + " AND ".join(where)
        + " ORDER BY rank DESC, id LIMIT ? OFFSET ?"
    )
    offset = 0
    size = min(limit, 256)
    result: list[dict] = []
    while len(result) < limit:
        page = c.execute(sql, [tsquery, *params, size, offset]).fetchall()
        for item in page:
            row = {k: v for k, v in dict(item).items() if k not in ("search_vector", "rank")}
            if eligible is None or eligible(row):
                result.append(row)
        offset += len(page)
        if len(page) < size:
            break
    return result[:limit]
