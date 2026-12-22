"""Small, provider-independent helpers for durable runtime evidence."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path
from typing import BinaryIO
import uuid
from .operation_metrics import stage


def publish_new_file(staged: Path, target: Path) -> None:
    """Atomically publish a closed local file once. The caller owns any remaining staging file."""
    if os.name == "nt":
        # On Windows rename fails when the destination exists. Hard links may
        # be unavailable even in an otherwise writable working directory.
        os.rename(staged, target)
    else:
        # POSIX rename could overwrite a concurrent winner.
        os.link(staged, target)


def read_bounded(stream: BinaryIO, limit: int, excess_reason: str) -> bytes:
    """Read to EOF in bounded chunks and reject an excess byte with the caller's error code.

    The amount allocated depends on bytes actually read, even for a sparse file
    or a file that grows during the read. No file size or cached result is trusted.
    """
    if limit < 0:
        raise ValueError("invalid_read_limit")
    collected = io.BytesIO()
    while True:
        remaining = limit - collected.tell()
        chunk = stream.read(min(64 * 1024, remaining + 1))
        if len(chunk) > remaining:
            raise ValueError(excess_reason)
        if not chunk:
            return collected.getvalue()
        collected.write(chunk)


def read_owner_key(path: str | Path) -> bytes:
    """Read at most 33 bytes so authorization can require exactly 32, including at replay."""
    location = Path(path)
    if not location.is_file():
        raise ValueError("owner_credential_unavailable")
    with location.open("rb") as stream:
        return stream.read(33)


def external_path(value: str | os.PathLike) -> Path:
    """Validate a writable destination before creation; no archive/Vault writes."""
    raw = Path(value).expanduser()
    if not raw.is_absolute():
        raise ValueError("absolute_working_path_required")
    path = raw.resolve()
    source = Path(__file__).resolve().parents[3]
    if (source / "pyproject.toml").exists() and path.is_relative_to(source):
        raise ValueError("working_path_in_product_source")
    # Reject reparse/symlink parents rather than silently selecting a different
    # writable root. This is local setup validation, not hostile-OS isolation.
    for parent in (raw, *raw.parents):
        native = io_path(parent)
        if native.is_symlink() or (hasattr(native, "is_junction") and native.is_junction()):
            raise ValueError("working_path_has_link_parent")
    return path


def canonical(value: object) -> str:
    """Serialize a JSON value exactly as used for operation digests."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    """Return the SHA-256 digest of the canonical UTF-8 representation."""
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def lock_file(stream: BinaryIO) -> None:
    """Take a non-blocking exclusive lock on the first byte; OSError means another owner holds it."""
    if stream.seek(0, os.SEEK_END) == 0:
        stream.write(b"0")
        stream.flush()
    stream.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock_file(stream: BinaryIO) -> None:
    """Release a lock taken by lock_file on the same stream."""
    stream.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


_SHA256 = re.compile(r"[0-9a-f]{64}")


def is_sha256(value: object) -> bool:
    """Return whether a value is a lowercase hexadecimal SHA-256 digest."""
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def io_path(path: str | os.PathLike[str]) -> Path:
    """Return a path suitable for native file I/O, including long Windows paths."""
    path = Path(path)
    if os.name != "nt":
        return path
    value = os.path.abspath(path)
    if value.startswith("\\\\?\\"):
        return Path(value)
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def write_new_json(path: Path, payload: object) -> None:
    """Create one JSON file exclusively, flushing its contents before returning."""
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8") + b"\n"
    descriptor = os.open(io_path(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with stage("disk_write", count=1, bytes=len(data)), os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        with stage("disk_fsync", count=1):
            os.fsync(stream.fileno())


def write_json(path: str | os.PathLike[str], value: object) -> None:
    """Durably replace a JSON file. A retry writes the complete value again."""
    data = canonical(value).encode("utf-8") + os.linesep.encode("ascii")
    with stage("disk_write", count=1, bytes=len(data)):
        _replace_json(path, data)


def _replace_json(path: str | os.PathLike[str], data: bytes) -> None:
    path = io_path(path)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            with stage("disk_fsync", count=1):
                os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                with stage("disk_fsync", count=1):
                    os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        if temporary.exists():
            temporary.unlink()
