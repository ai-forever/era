"""Audit and export the checkout independently of any one build.

    python tools/release/sources.py                      # fast sanity check (also run by build.py)
    python tools/release/sources.py --tracked             # match every git-tracked path to the inventory
    python tools/release/sources.py --export out.zip      # export the tracked tree, no history or caches

Without flags this only confirms that every top-level entry of the checkout is covered by
tools/release/layout.py (shipped, deliberately excluded, or a known non-shipped tool/cache
directory) -- a fast check worth running before the slower build. --tracked additionally
walks every file Git actually tracks and rejects symlinks, junctions and file types outside
a small allow-list for this project, as a defense against an unexpected binary, credential
or personal file landing in a commit. Neither flag can prove the absence of private data on
its own; the release checklist (docs/en/release.md) still calls for a human review.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout  # noqa: E402

# Files this project is expected to track. Anything else is flagged for a human look,
# even when it is otherwise a harmless, ordinary file.
ALLOWED_SUFFIXES = {
    ".py",
    ".md",
    ".txt",
    ".yml",
    ".yaml",
    ".json",
    ".jsonl",
    ".typed",
    ".mako",
    ".ini",
    ".ps1",
    ".lock",
    ".toml",
    ".in",
    ".svg",
    ".png",
}
ALLOWED_NAMES = {".gitignore", ".pre-commit-config.yaml", "LICENSE"}
# tools/release/** ships in a full source export but never in the offline
# install bundle, and is therefore absent from layout.files(). MANIFEST.in only drives
# sdist packaging.
NOT_IN_LAYOUT = ("tools/release",)
NOT_IN_LAYOUT_FILES = {"MANIFEST.in"}


def tracked(root: Path) -> list[tuple[str, str]]:
    """(mode, path) for every path Git tracks, including the release tooling."""
    out = subprocess.run(["git", "ls-files", "-s"], cwd=root, check=True, capture_output=True, text=True).stdout
    rows = []
    for line in out.splitlines():
        header, _, path = line.partition("\t")
        mode = header.split(" ", 1)[0]
        rows.append((mode, path))
    return rows


def accounted_for(path: str, shipped: set[str]) -> bool:
    if path in shipped or path in NOT_IN_LAYOUT_FILES:
        return True
    return any(path == name or path.startswith(name + "/") for name in NOT_IN_LAYOUT)


def check_tracked(root: Path) -> list[str]:
    """Every tracked file must be a real file of an expected type, accounted for by the layout."""
    problems = []
    shipped = set(layout.files(root))
    entries = tracked(root)
    for extra in sorted(shipped.difference(path for _, path in entries)):
        problems.append(f"untracked bundle file: {extra}")
    for mode, path in entries:
        if any(layout.local_only(part) for part in Path(path).parts):
            problems.append(f"local artifact in Git: {path}")
        if mode != "100644" and mode != "100755":
            problems.append(f"not an ordinary tracked file (mode {mode}): {path}")
            continue
        if not accounted_for(path, shipped):
            problems.append(f"tracked but not in tools/release/layout.py and not under tools/release/: {path}")
        suffix = Path(path).suffix
        if suffix not in ALLOWED_SUFFIXES and Path(path).name not in ALLOWED_NAMES:
            problems.append(f"unexpected file type ({suffix or 'no extension'}): {path}")
    return problems


def export(root: Path, destination: Path) -> None:
    """Export exactly the tracked tree (no .git, caches, venvs or downloaded dependencies)."""
    if destination.exists():
        raise SystemExit(f"{destination} already exists; remove it first")
    subprocess.run(["git", "archive", "--format=zip", "--output", str(destination), "HEAD"], cwd=root, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--tracked", action="store_true", help="match every git-tracked path to the source inventory")
    group.add_argument("--export", type=Path, help="write the tracked tree, without history or caches, to this ZIP")
    args = parser.parse_args()
    if args.export:
        export(layout.ROOT, args.export)
        return 0
    stray = layout.unaccounted()
    if stray:
        raise SystemExit("Top-level entries missing from tools/release/layout.py: " + ", ".join(stray))
    if args.tracked:
        problems = check_tracked(layout.ROOT)
        if problems:
            raise SystemExit("\n".join(problems))
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
