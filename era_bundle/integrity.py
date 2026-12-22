"""Verify the unpacked edition before consuming files from its wheelhouses."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat

from .platforms import wanted
from .version import VERSION

MANIFEST = "BUNDLE_CONTENTS.json"


def verify(bundle, host=None):
    """Check the unpacked edition's own integrity, and optionally that it targets this host.

    `host` is the running host's own route (`era_bundle.host.host_platform()`), passed in
    by the installer. A platform-specific bundle only ships that platform's dependency
    wheels, so the mismatch must be caught here, before `pip install` reaches for a wheel
    that is not there and fails with a confusing, unrelated resolution error. A universal
    bundle (no `platform` in the manifest) carries every platform and is never rejected
    here. The build and candidate-verification paths pass no `host` and are unaffected:
    building or checking a bundle for a platform other than the one running the build is
    the normal, intended use there.
    """
    root = Path(bundle).resolve(strict=True)
    manifest_path = root / MANIFEST
    if not stat.S_ISREG(manifest_path.lstat().st_mode):
        raise ValueError("invalid_bundle_manifest")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "era-external-package-v1" or manifest.get("version") != VERSION:
        raise ValueError("unsupported_bundle")
    entries = {}
    for record in manifest["entries"]:
        name = record["path"]
        path = PurePosixPath(name)
        if (
            not path.parts
            or path.is_absolute()
            or ".." in path.parts
            or path.as_posix() != name
            or "\\" in name
            or name in entries
            or name == manifest_path.name
        ):
            raise ValueError("invalid_bundle_path")
        entries[name] = record

    found = set()

    def raise_error(error):
        raise error

    for directory, dirs, filenames in os.walk(root, onerror=raise_error, followlinks=False):
        parent = Path(directory)
        for dirname in dirs:
            if not stat.S_ISDIR((parent / dirname).lstat().st_mode):
                raise ValueError("invalid_bundle_path")
        for filename in filenames:
            file = parent / filename
            name = file.relative_to(root).as_posix()
            metadata = file.lstat()
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("invalid_bundle_path")
            # Finder and Explorer folder metadata may appear in any unpacked directory.
            if name == manifest_path.name or filename in {".DS_Store", "Thumbs.db", "desktop.ini"}:
                continue
            if name not in entries:
                # Users can keep a notebook, ZIP or notes alongside the unpacked
                # edition. Its shipped directories and Python import paths are closed.
                if parent == root and file.suffix.lower() in {".md", ".txt", ".zip", ".ipynb"}:
                    continue
                if parent == root / ".ipynb_checkpoints" and file.suffix.lower() in {".ipynb", ".md", ".txt"}:
                    continue
                raise ValueError("unexpected_bundle_file: " + name)
            record = entries[name]
            if metadata.st_size != record["size"]:
                raise ValueError("bundle_integrity_failed: " + name)
            with file.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != record["sha256"]:
                raise ValueError("bundle_integrity_failed: " + name)
            found.add(name)
    from .version import WHEEL

    locked = json.loads((root / "requirements/wheels.json").read_text("utf-8"))
    platform = manifest.get("platform")
    if host is not None and platform is not None and platform != host:
        raise ValueError(f"bundle_platform_mismatch: this bundle targets {platform}, this host is {host}")
    expected = {name: digest for name, digest in locked.items() if wanted(name, platform)}
    actual = {name.removeprefix("dependencies/"): row["sha256"] for name, row in entries.items() if name.startswith("dependencies/")}
    if not expected or expected != actual or {n for n in found if n.startswith("wheels/")} != {"wheels/" + WHEEL}:
        raise ValueError("locked_wheel_inventory_mismatch")
    if found != entries.keys():
        raise ValueError("bundle_files_missing")
