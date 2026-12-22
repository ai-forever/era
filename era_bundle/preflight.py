"""Validate the Linux interpreter and local-filesystem destination of the data root.

Era's `core` memory moved from a local SQLite file to Postgres; this check
predates that move and has not been reconsidered for it yet (see
docs/ru/postgres-migration.md). Other local files still live under the data
root (the host key, hook-capture logical paths, outputs), so the check is
kept rather than silently dropped.
"""

import argparse
import importlib.util
import os
from pathlib import Path
import platform
import re
import sys


LOCAL_FILESYSTEMS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "zfs", "overlay", "tmpfs"}


def mounts():
    # Mountinfo encodes spaces, tabs and backslashes with octal escapes.
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before, after = line.split(" - ", 1)
        fields = before.split()
        target = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4]))
        yield fields[2], target, after.split()[0]


def filesystem_type(path):
    path = Path(path).expanduser().resolve()
    while not path.exists():
        path = path.parent
    dev = path.stat().st_dev
    device = f"{os.major(dev)}:{os.minor(dev)}"
    candidates = []
    for dev_id, target, kind in mounts():
        if dev_id == device and path.is_relative_to(target):
            candidates.append((len(target.parts), kind))
    if not candidates:
        raise ValueError("Could not determine the filesystem for --data-root.")
    return max(candidates, key=lambda entry: entry[0])[1]


def check(data_root):
    if sys.platform != "linux" or platform.machine().lower() != "x86_64" or sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12):
        raise ValueError("Select a Linux x86_64 environment (for example an ML Space Jupyter image) with CPython 3.12.")
    libc = os.confstr("CS_GNU_LIBC_VERSION") or ""
    version = re.fullmatch(r"glibc (\d+)\.(\d+)(?:\.\d+)?", libc)
    if not version or tuple(map(int, version.groups())) < (2, 34):
        raise ValueError("Select a glibc 2.34 or newer Linux image for the bundled wheels.")
    if not importlib.util.find_spec("venv") or not importlib.util.find_spec("ensurepip"):
        raise ValueError("Use an image with the venv and ensurepip modules for CPython 3.12.")
    root = Path(data_root).expanduser()
    if not root.is_absolute():
        raise ValueError("Supply an absolute path for --data-root.")
    if any(part.is_symlink() for part in (root, *root.parents)):
        raise ValueError("Choose an absolute --data-root without symbolic links in its path.")
    root = root.resolve()
    fs = filesystem_type(root)
    # These filesystem types support local POSIX locking. Network mounts and
    # unknown types require a separately qualified storage configuration.
    if fs not in LOCAL_FILESYSTEMS:
        raise ValueError(f"{fs} is not supported for live Era memory. Choose a private local POSIX volume; see docs/ru/INSTALL.md.")
    for _, target, kind in mounts():
        if (
            target != root
            and target.is_relative_to(root)
            and kind not in LOCAL_FILESYSTEMS
            and target.exists()
            and filesystem_type(target) not in LOCAL_FILESYSTEMS
        ):
            raise ValueError(f"Nested {kind} mount at {target} is not supported for live Era memory.")
    return libc, fs


def main():
    """Check the Linux prerequisites and print a one-line summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True)
    args = parser.parse_args()
    try:
        libc, fs = check(args.data_root)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"{exc}\n")
    print(f"Linux prerequisites satisfied: CPython 3.12, Linux x86_64, {libc}, owner filesystem {fs}")


if __name__ == "__main__":
    main()
