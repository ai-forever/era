"""Install this bundled skill into one Codex project or the user's Codex profile."""

import argparse
import filecmp
import os
from pathlib import Path
import shutil
import sys
import tempfile


def same_contents(source, destination):
    if not destination.is_dir() or destination.is_symlink():
        return False
    source_files = {p.relative_to(source) for p in source.rglob("*") if p.is_file()}
    destination_files = {p.relative_to(destination) for p in destination.rglob("*") if p.is_file()}
    return source_files == destination_files and all(
        not (destination / entry).is_symlink() and filecmp.cmp(source / entry, destination / entry, shallow=False) for entry in source_files
    )


def display_path(path, stream):
    """Keep the original path readable in status messages on the selected stream."""
    encoding = getattr(stream, "encoding", None)
    if encoding is None:
        return str(path)
    return str(path).encode(encoding, errors="backslashreplace").decode(encoding)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    scope = args.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project", type=Path, help="Existing Codex project directory")
    scope.add_argument("--user", action="store_true", help="Install for this Codex user")
    choice = args.parse_args()
    if choice.user:
        profile = os.environ.get("CODEX_HOME") or Path.home() / ".codex"
        skills = Path(profile).expanduser().resolve() / "skills"
    else:
        project = choice.project.expanduser().resolve()
        if not project.is_dir():
            args.error("The selected project directory must already exist.")
        skills = project / ".agents" / "skills"
    source = Path(__file__).resolve().parents[1]
    destination = skills / "era"
    if destination.is_symlink() or destination.exists():
        if same_contents(source, destination):
            print(f"Era skill is already installed at {display_path(destination, sys.stdout)}")
            return
        args.error(f"An existing skill differs at {display_path(destination, sys.stderr)}. Select the desired version before updating it.")
    if destination.resolve().is_relative_to(source):
        args.error("Select a profile or a project outside the source skill.")
    skills.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=skills) as temporary:
        staged = Path(temporary) / "era"
        shutil.copytree(source, staged)
        staged.rename(destination)
    print(f"Installed Era skill at {display_path(destination, sys.stdout)}")


if __name__ == "__main__":
    main()
