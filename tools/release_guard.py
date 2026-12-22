"""Tie release admission to the build digest and all five independent checks."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from era_bundle.version import VERSION, WHEEL

REQUIRED = ("lint", "integration", "linux-x64", "windows-x64", "macos-arm64")


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def integration_result(report: Path) -> int:
    """Only credit a complete passing run with the database concurrency exercise enabled."""
    cases = ET.parse(report).findall(".//testcase")
    require(any(c.get("name") == "test_mixed_receipt_load" for c in cases), "missing_concurrency_test")
    require(not any(c.find(tag) is not None for c in cases for tag in ("skipped", "failure", "error")), "incomplete_integration")
    return len(cases)


def verify_entry(kit: zipfile.ZipFile, entry: dict) -> None:
    """Verify each member even if the outer ZIP and checksum agree."""
    name = entry["path"]
    path = PurePosixPath(name)
    require(
        bool(path.parts) and path.as_posix() == name and not path.is_absolute() and ".." not in path.parts and "\\" not in name and ":" not in name,
        "unsafe_entry",
    )
    info = kit.getinfo(name)
    require(not info.is_dir() and info.external_attr >> 28 != 10, "unsafe_entry")
    require(entry.get("size", info.file_size) == info.file_size, "member_size")
    digest = hashlib.sha256()
    with kit.open(info) as member:
        while chunk := member.read(1024 * 1024):
            digest.update(chunk)
    require(digest.hexdigest() == entry["sha256"], "member_digest")


def candidate(archive: Path, commit: str, expected: str) -> dict[str, str]:
    """Match both the exact artifact and the source version used by every job."""
    require(bool(re.fullmatch(r"[a-f0-9]{40}", commit)), "invalid_commit")
    require(archive.name == f"era-{VERSION}.zip", "archive_version")
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(expected == actual, "artifact_digest")
    require(Path(f"{archive}.sha256").read_text("ascii") == f"{actual}  {archive.name}\n", "checksum_file")
    with zipfile.ZipFile(archive) as kit:
        manifest = kit.read("BUNDLE_CONTENTS.json")
        info = json.loads(manifest)
        require(info["version"] == VERSION and info["schema"] == "era-external-package-v1", "manifest_version")
        require(kit.read("src/era/_version.py").replace(b"\r\n", b"\n") == (ROOT / "src/era/_version.py").read_text("utf8").encode(), "source_version")
        entries = {row["path"]: row["sha256"] for row in info["entries"]}
        require(
            len(entries) == len(info["entries"]) and len(entries) + 1 == len(kit.namelist()) and set(kit.namelist()) == set(entries) | {"BUNDLE_CONTENTS.json"},
            "archive_inventory",
        )
        require(len({name.casefold() for name in kit.namelist()}) == len(kit.namelist()), "ambiguous_entry")
        for row in info["entries"]:
            verify_entry(kit, row)
        wheel = entries["wheels/" + WHEEL]
    return dict(commit=commit, version=VERSION, zip_sha256=actual, wheel_sha256=wheel, manifest_sha256=hashlib.sha256(manifest).hexdigest())


def evidence(binding: dict[str, str], check: str, result: str) -> dict[str, str]:
    require(check in REQUIRED and result == "success", "incomplete_check")
    return {**binding, "check": check, "result": result}


def validate(binding: dict[str, str], receipts: Path, tag: str) -> None:
    """Reject missing, stale, skipped or failed checks, including individual matrix legs."""
    require(tag == f"v{VERSION}", "tag_version")
    for name in REQUIRED:
        path = receipts / f"proof-{name}" / "proof.json"
        require(path.is_file() and json.loads(path.read_bytes()) == evidence(binding, name, "success"), f"invalid_proof:{name}")


def check_publication(enabled: object, tag_commit: str, commit: str) -> None:
    require(enabled is True, "private_reporting_unavailable")
    require(tag_commit == commit, "release_tag_moved")


def api(endpoint: str, selector: str) -> str:
    return subprocess.check_output(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{endpoint}", "--jq", selector], text=True).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--check", choices=REQUIRED)
    parser.add_argument("--result")
    parser.add_argument("--proofs", type=Path)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    commit = os.environ["GITHUB_SHA"]
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == commit, "wrong_checkout")
    binding = candidate(args.archive, commit, os.environ["ZIP_SHA256"])
    if args.check:
        receipt = evidence(binding, args.check, args.result or "")
        with Path("proof.json").open("x", encoding="utf-8") as file:
            json.dump(receipt, file, sort_keys=True)
    if args.proofs:
        tag = os.environ["GITHUB_REF_NAME"] if os.environ["GITHUB_REF_TYPE"] == "tag" else f"v{VERSION}"
        validate(binding, args.proofs, tag)
    if args.publish:
        require(bool(args.proofs) and os.environ["GITHUB_EVENT_NAME"] == "push" and os.environ["GITHUB_REF_TYPE"] == "tag", "not_a_tag_push")
        check_publication(json.loads(api("private-vulnerability-reporting", ".enabled | @json")), api(f"commits/refs%2Ftags%2Fv{VERSION}", ".sha"), commit)
    print(json.dumps(binding, sort_keys=True))


if __name__ == "__main__":
    main()
