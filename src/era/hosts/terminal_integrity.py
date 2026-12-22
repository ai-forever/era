"""Offline integrity of the release inventory, the installed wheel and the pinned dependencies."""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import os
from pathlib import Path
import re
import sys

from ..experience.memory_readiness import strict_json
from .terminal_profile import VERSION, _sha


def package_integrity(root: str | Path) -> dict:
    """Verify the release inventory."""
    path = Path(root).resolve()
    try:
        manifest = strict_json((path / "TERMINAL_CONTENTS.json").read_text("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("schema") != "era-terminal-release-v1":
            raise ValueError("release_manifest_schema")
        expected = {}
        for row in manifest["entries"]:
            relative = Path(row["path"])
            if relative.is_absolute() or ".." in relative.parts or row["path"] in expected:
                raise ValueError("release_manifest_path")
            expected[row["path"]] = row["sha256"]
        actual = {
            file.relative_to(path).as_posix(): _sha(file.read_bytes())
            for file in path.rglob("*")
            if file.is_file() and file != path / "TERMINAL_CONTENTS.json" and not any(x in file.parts for x in ("__pycache__", ".git"))
        }
        return {
            "status": "verified" if expected == actual else "invalid",
            "reason": None if expected == actual else "release_files_or_hashes_changed",
            "files": len(actual),
        }
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "invalid", "reason": "release_manifest_missing_or_invalid"}


def installed_package_integrity() -> dict:
    """Check the executing installed package against wheel RECORD, without imports.

    RECORD is local integrity evidence, not a signature or protection against
    an attacker who can rewrite both installed code and its metadata.
    """
    try:
        distribution = importlib.metadata.distribution("era-terminal")
    except importlib.metadata.PackageNotFoundError:
        return {"status": "not_installed", "reason": "installed_distribution_not_found"}
    if distribution.version != VERSION:
        return {"status": "invalid", "reason": "installed_product_version_mismatch"}
    files = distribution.files
    if not files:
        return {"status": "invalid", "reason": "installed_record_missing"}
    execution = Path(__file__).resolve()
    package = execution.parents[1]
    if not any(
        str(item).replace("\\", "/") == "era/hosts/terminal_integrity.py" and Path(str(distribution.locate_file(item))).resolve() == execution for item in files
    ):
        return {"status": "source_checkout", "reason": "executing_source_not_installed_distribution"}
    checked, issues = 0, []
    for item in files:
        relative = str(item).replace("\\", "/")
        expected = item.hash
        if expected is None:
            if not (relative.endswith(".dist-info/RECORD") or relative.endswith(".pyc")):
                issues.append({"file": relative, "reason": "unhashed_distribution_file"})
            continue
        if expected.mode != "sha256":
            issues.append({"file": relative, "reason": "unsupported_record_hash"})
            continue
        try:
            raw = Path(str(distribution.locate_file(item))).read_bytes()
            actual = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
            if actual != expected.value or (item.size is not None and item.size != len(raw)):
                issues.append({"file": relative, "reason": "installed_file_changed"})
            checked += 1
        except OSError:
            issues.append({"file": relative, "reason": "installed_file_missing_or_unreadable"})
    # RECORD alone cannot enumerate unrecorded code. Compare the Python source
    # inventory only for this distribution's concrete Era package; a shared
    # namespace package has no owned __init__.py and keeps RECORD-only semantics.
    marker = next((item for item in files if str(item).replace("\\", "/") == "era/__init__.py"), None)
    inventory_checked = marker is not None and Path(str(distribution.locate_file(marker))).resolve().parent == package
    if inventory_checked:
        recorded_modules = {
            str(item).replace("\\", "/")
            for item in files
            if str(item).replace("\\", "/").startswith("era/") and str(item).endswith(".py") and "__pycache__" not in Path(str(item)).parts
        }
        actual_modules = set()

        def inventory_error(_error: OSError) -> None:
            issues.append({"file": "era", "reason": "installed_module_tree_unreadable"})

        for directory, subdirs, names in os.walk(package, followlinks=False, onerror=inventory_error):
            retained = []
            for name in subdirs:
                child = Path(directory) / name
                if name == "__pycache__":
                    continue
                if child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                    issues.append({"file": "era/" + child.relative_to(package).as_posix(), "reason": "installed_module_tree_linked"})
                    continue
                retained.append(name)
            subdirs[:] = retained
            for name in names:
                if name.endswith(".py"):
                    actual_modules.add("era/" + (Path(directory) / name).relative_to(package).as_posix())
        issues.extend({"file": name, "reason": "unrecorded_product_module"} for name in sorted(actual_modules - recorded_modules))
    return {
        "status": "invalid" if issues else "verified",
        "kind": "installed_wheel_record",
        "files_checked": checked,
        "issues": issues,
        "signature_verified": False,
        "python_module_inventory_checked": inventory_checked,
    }


def dependency_report() -> dict:
    """Check exact runtime pins, including environment markers, without loading packages."""
    source_lock = Path(__file__).resolve().parents[3] / "requirements" / "runtime.lock"
    if source_lock.is_file():
        requirements = source_lock.read_text("utf-8").splitlines()
        source = "runtime_lock"
    else:
        try:
            requirements = importlib.metadata.requires("era-terminal") or []
        except importlib.metadata.PackageNotFoundError:
            requirements = []
        source = "installed_metadata"
    rows, unrecognized = {}, []
    for requirement in requirements:
        requirement = requirement.strip()
        if not requirement or requirement.startswith("#"):
            continue
        spec, separator, marker = requirement.partition(";")
        if separator:
            marker = marker.strip().replace('"', "'")
            if marker != "sys_platform == 'win32'":
                unrecognized.append("unsupported_dependency_marker")
                continue
            if sys.platform != "win32":
                continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)\s*==\s*([A-Za-z0-9_.+!-]+)", spec.strip())
        if not match:
            unrecognized.append("dependency_not_exactly_pinned")
            continue
        name, expected = match.groups()
        try:
            actual = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            actual = None
        rows[name] = {"expected": expected, "actual": actual, "status": "missing" if actual is None else "ok" if actual == expected else "version_mismatch"}
    return {
        "source": source,
        "packages": rows,
        "issues": sorted(set(unrecognized)),
        "verified": bool(rows) and not unrecognized and all(row["status"] == "ok" for row in rows.values()),
    }
