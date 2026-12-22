"""Verify a release candidate independently of the development checkout.

    python tools/release/check_candidate.py lint [archive.zip]
    python tools/release/check_candidate.py integration [archive.zip]

Without an archive, both checks run against this checkout directly. With one, the archive is verified and extracted to its own
temporary copy first, and every check then runs against those extracted files, never against
the checkout — proving the exact bytes that would ship, not whatever the working tree
currently contains. `integration` additionally requires ERA_PG_* already pointing at a
database (see with_postgres.py) and demands a clean run: no skipped, failed or errored test,
and the concurrent receipt exercise (test_mixed_receipt_load) must actually have run.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release_guard import integration_result  # noqa: E402


def unpack(archive: Path, destination: Path) -> None:
    """Unpack the ZIP into an empty folder, refusing members that would leave it."""
    root = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            if not (root / name).resolve().is_relative_to(root):
                raise SystemExit(f"unsafe member in archive: {name}")
        bundle.extractall(destination)


def candidate_root(archive: Path | None, work: Path) -> Path:
    """The checkout, or an independent extracted copy of the given archive."""
    if archive is None:
        return ROOT
    sys.path.insert(0, str(ROOT))
    from era_bundle.integrity import verify

    extracted = work / "extracted"
    unpack(archive, extracted)
    verify(extracted)
    return extracted


def lint(root: Path) -> None:
    subprocess.run([sys.executable, str(root / "tools" / "check_quality.py")], cwd=root, check=True)


def integration(root: Path, work: Path) -> None:
    missing = [name for name in ("ERA_PG_HOST", "ERA_PG_USER", "ERA_PG_PASSWORD", "ERA_PG_DBNAME") if not os.environ.get(name)]
    if missing:
        raise SystemExit("integration needs a disposable database; run this under tools/release/with_postgres.py: missing " + ",".join(missing))
    report = work / "junit.xml"
    env = {**os.environ, "ERA_RUN_ISOLATED_STORAGE_TESTS": "yes", "ERA_RUN_RECEIPT_LOAD": "yes", "PYTHONUTF8": "1"}
    subprocess.run([sys.executable, "-m", "pytest", "-q", "--junitxml", str(report)], cwd=root, env=env, check=True)
    cases = integration_result(report)
    print(f"integration: {cases} test cases, none skipped or failed, the concurrency exercise ran")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("lint", "integration"))
    parser.add_argument("archive", type=Path, nargs="?")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="era-candidate-") as scratch:
        work = Path(scratch)
        root = candidate_root(args.archive, work)
        if args.mode == "lint":
            lint(root)
        else:
            integration(root, work)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
