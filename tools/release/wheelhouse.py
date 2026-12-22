"""Download the pinned wheels for the supported platforms, or for one of them. Nothing is built from source.

The resulting file set must match requirements/wheels.json exactly (same names, same
SHA-256). That lock file is the actual supply-chain pin: runtime.lock pins package
versions, wheels.json pins the exact bytes a disposable build is allowed to ship.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from era_bundle.platforms import PLATFORMS, ROUTES, select, wanted, wheel_platforms  # noqa: E402, F401

PYTHON = ("--python-version", "3.12", "--implementation", "cp", "--abi", "cp312", "--abi", "abi3", "--abi", "none")
SUPPORTED_MARKER = "sys_platform == 'win32'"


def pins(lock: Path, sys_platform: str | None = None, *, bundled: frozenset[str] = frozenset()) -> list[str]:
    """Keep runtime pins for sys_platform plus packages required by the bundle inventory. None keeps all pins."""
    selected = []
    for line in lock.read_text(encoding="utf-8").splitlines():
        spec, separator, marker = line.partition(";")
        if not spec.strip() or spec.lstrip().startswith("#"):
            continue
        if "==" not in spec:
            raise ValueError(f"unpinned requirement: {line!r}")
        if separator and sys_platform is not None:
            if marker.strip().replace('"', "'") != SUPPORTED_MARKER:
                raise ValueError(f"unsupported environment marker: {line!r}")
            name = re.sub(r"[-_.]+", "_", spec.partition("==")[0].strip()).lower()
            if sys_platform != "win32" and name not in bundled:
                continue
        selected.append(spec.strip())
    return selected


def download(requirements: list[str], destination: Path, extra: tuple[str, ...] = ()) -> None:
    """Fetch exactly these pins as binary wheels, without resolving or building anything."""
    with tempfile.TemporaryDirectory(prefix="era-pins-") as scratch:
        listing = Path(scratch) / "requirements.txt"
        listing.write_text("\n".join(requirements) + "\n", encoding="utf-8")
        command = [
            sys.executable,
            "-m",
            "pip",
            "download",
            "--disable-pip-version-check",
            "--no-deps",
            "--only-binary=:all:",
            *extra,
            "-r",
            str(listing),
            "-d",
            str(destination),
        ]
        subprocess.run(command, check=True)


def runtime_wheels(lock: Path, destination: Path, platform: str | None = None) -> None:
    """The runtime dependencies for Windows x64, macOS arm64 and Linux x86-64 in one folder, or only for the named platform."""
    destination.mkdir(parents=True, exist_ok=True)
    inventory = locked_hashes(lock.with_name("wheels.json"))
    for target, route in select(platform).items():
        # A Windows-only runtime dependency can still ship on every route (e.g. tzdata).
        bundled = frozenset(name.partition("-")[0].lower() for name in inventory if wanted(name, target))
        flags = list(PYTHON)
        for tag in route["platforms"]:
            flags += ["--platform", tag]
        download(pins(lock, route["sys_platform"], bundled=bundled), destination, tuple(flags))


def locked_hashes(lock_json: Path) -> dict[str, str]:
    """The committed name -> SHA-256 pins that every fetched wheel must match exactly."""
    return json.loads(lock_json.read_text(encoding="utf-8"))


def missing_locked(destination: Path, lock_json: Path, platform: str | None = None) -> list[str]:
    """Locked wheels of the platform that are not in the folder yet; a shared cache may lack them."""
    want = {name for name in locked_hashes(lock_json) if wanted(name, platform)}
    have = {p.name for p in destination.glob("*.whl")}
    return sorted(want - have)


def verify_locked(destination: Path, lock_json: Path, platform: str | None = None) -> None:
    """Fail if the downloaded wheels differ at all (missing, extra or different bytes) from the lock.

    A newly published, same-named wheel (a yanked-and-replaced release) or a route that
    resolved to an unexpected build must never ship silently: that is exactly the drift
    this check exists to catch. A platform build is checked against that platform's pins only.
    """
    want = {name: value for name, value in locked_hashes(lock_json).items() if wanted(name, platform)}
    have = {p.name: hashlib.file_digest(p.open("rb"), "sha256").hexdigest() for p in sorted(destination.glob("*.whl")) if wanted(p.name, platform)}
    missing = sorted(want.keys() - have.keys())
    extra = sorted(have.keys() - want.keys())
    mismatched = sorted(name for name in want.keys() & have.keys() if want[name] != have[name])
    if missing or extra or mismatched:
        raise ValueError(f"locked_wheel_inventory_mismatch: missing={missing} extra={extra} mismatched={mismatched}")
