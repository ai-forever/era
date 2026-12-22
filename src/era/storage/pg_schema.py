"""Derive a root's Postgres schema name from its logical path.

A standalone leaf module independent of lazy process settings so that
``database.py``, ``owner_profile.py``, ``schema_readiness.py`` and
``full_snapshot.py`` can all use it without importing one another.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

_DEFAULT_DATA_DIR = Path.home() / ".era" / "data"


def legacy_profile_schema(path: Path) -> str | None:
    """Return the old, ambiguous SQL identifier for an explicitly named default profile."""
    path = path.resolve()
    if path.parent != _DEFAULT_DATA_DIR.resolve() or not path.name.startswith("era-") or path.suffix != ".db":
        return None
    profile = path.stem[4:]
    safe = "".join(ch if ch.isalnum() else "_" for ch in profile.lower())
    return (("core_" if safe[:1].isalpha() else "core_p") + safe).encode()[:63].decode(errors="ignore")


def profile_identity(path: Path) -> str:
    """Named profiles use the original, case-sensitive name, including punctuation."""
    return hashlib.sha256(str(path.resolve()).encode()).hexdigest()


def schema_name(path: Path) -> str:
    """Derive this root's Postgres schema name from its (never-created) logical path.

    Every distinct root must map to a distinct schema, the same isolation
    separate SQLite files gave: a standalone ``data_dir`` or a test's
    temporary ``ERA_DATA_DIR`` must never collide with the real installation
    or with each other, even when both use the default (profile-less) path
    shape. Only the one true default root — unset ``ERA_DATA_DIR``, no
    profile — gets the friendly fixed name "core".
    """
    path = path.resolve()
    if path == (_DEFAULT_DATA_DIR / "era.db").resolve():
        return "core"
    if legacy_profile_schema(path) is not None:
        return "profile_" + profile_identity(path)[:40]
    # Every other root (standalone data_dir, or a non-default ERA_DATA_DIR,
    # including test roots) gets a name derived from its full logical path,
    # so distinct roots never share a schema.
    return "core_" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
