"""Build the distribution: stage the files, add the wheels, write the manifest and pack one ZIP.

    python tools/release/build.py [--out ../era-builds/dist] [--cache ../era-builds/cache/universal] [--platform windows-x64|macos-arm64|linux-x86_64]

The result is ../era-builds/dist/era-<version>/ (the unpacked bundle) and ../era-builds/dist/era-<version>.zip. With --platform
the names carry the platform (../era-builds/dist/era-<version>-<platform>/) and dependencies/ holds the wheels
of that platform only; without it the bundle is universal. The dependency wheels are downloaded
from PyPI and checked against requirements/wheels.json; --cache keeps them between runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout  # noqa: E402
import wheelhouse  # noqa: E402

sys.path.insert(0, str(layout.ROOT))
from era_bundle.integrity import MANIFEST, verify  # noqa: E402
from era_bundle.platforms import PLATFORMS  # noqa: E402
from era_bundle.version import VERSION, WHEEL, read_version  # noqa: E402

DEFAULT_OUT = Path(os.environ.get("ERA_BUILD_DIR") or layout.ROOT.parent / "era-builds" / "dist")
SCHEMA = "era-external-package-v1"
# Fixed timestamp of ZIP members when the build does not take one from the environment.
DEFAULT_EPOCH = 1767225600


def source_date_epoch() -> int:
    """Return SOURCE_DATE_EPOCH, else the time of the last commit, else a constant."""
    if os.environ.get("SOURCE_DATE_EPOCH", "").isdigit():
        return int(os.environ["SOURCE_DATE_EPOCH"])
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%ct"], cwd=layout.ROOT, capture_output=True, text=True, check=True).stdout.strip()
        return int(out) if out.isdigit() else DEFAULT_EPOCH
    except (OSError, subprocess.CalledProcessError):
        return DEFAULT_EPOCH


def stage_files(stage: Path) -> None:
    """Copy every shipped file of the checkout to its place in the bundle."""
    stray = layout.unaccounted()
    if stray:
        raise SystemExit("Top-level entries missing from tools/release/layout.py: " + ", ".join(stray))
    for target, source in layout.files().items():
        destination = stage / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        shutil.copymode(source, destination)


def build_wheel(stage: Path, epoch: int) -> None:
    """Build the era-terminal wheel from the staged sources, away from the checkout."""
    with tempfile.TemporaryDirectory(prefix="era-wheel-") as scratch:
        tree = Path(scratch) / "tree"
        tree.mkdir()
        for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
            shutil.copyfile(stage / name, tree / name)
        shutil.copytree(stage / "src", tree / "src")
        shutil.copytree(stage / "requirements", tree / "requirements")
        out = stage / "wheels"
        out.mkdir()
        env = {**os.environ, "SOURCE_DATE_EPOCH": str(epoch)}
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--no-deps", "-w", str(out), str(tree)], check=True, env=env)
    built = sorted(path.name for path in out.iterdir())
    if built != [WHEEL]:
        raise SystemExit(f"Expected exactly {WHEEL}, built {built}")


def fetch_wheelhouses(stage: Path, cache: Path | None, platform: str | None = None) -> None:
    """Fill dependencies/ with the runtime wheels: for all platforms, or for the named one only.

    Every fetched wheel must match requirements/wheels.json byte for byte (see
    wheelhouse.verify_locked); a cached folder from a previous run is checked again
    rather than trusted blindly, since the lock file may have moved on since then.
    """
    lock = stage / "requirements"
    target = (cache / "dependencies") if cache else (stage / "dependencies")
    if not cache or not target.is_dir() or wheelhouse.missing_locked(target, lock / "wheels.json", platform):
        wheelhouse.runtime_wheels(lock / "runtime.lock", target, platform)
    wheelhouse.verify_locked(target, lock / "wheels.json", platform)
    if cache:
        destination = stage / "dependencies"
        destination.mkdir(parents=True)
        for wheel in sorted(target.glob("*.whl")):
            if wheelhouse.wanted(wheel.name, platform):
                shutil.copyfile(wheel, destination / wheel.name)


def stage_name(version: str, platform: str | None) -> str:
    """Name of the unpacked bundle: era-<version>, or era-<version>-<platform> for a platform build."""
    return f"era-{version}-{platform}" if platform else f"era-{version}"


def write_manifest(stage: Path, platform: str | None = None) -> None:
    """List every file of the bundle with its size and SHA-256."""
    entries = []
    for path in sorted(p for p in stage.rglob("*") if p.is_file()):
        relative = path.relative_to(stage).as_posix()
        if relative == MANIFEST:
            continue
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        entries.append({"path": relative, "size": path.stat().st_size, "sha256": digest})
    manifest = {"schema": SCHEMA, "version": VERSION, "entries": entries}
    if platform:
        manifest["platform"] = platform
    (stage / MANIFEST).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def pack(stage: Path, archive: Path, epoch: int) -> None:
    """Write a ZIP with the bundle at its root, in a fixed order and with fixed timestamps."""
    moment = time.gmtime(max(epoch, 315532800))
    stamp = (moment.tm_year, moment.tm_mon, moment.tm_mday, moment.tm_hour, moment.tm_min, moment.tm_sec)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for path in sorted(p for p in stage.rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(path.relative_to(stage).as_posix(), stamp)
            info.compress_type = zipfile.ZIP_STORED if path.suffix == ".whl" else zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            bundle.writestr(info, path.read_bytes())


def main() -> int:
    """Build ../era-builds/dist/era-<version>/ and ../era-builds/dist/era-<version>.zip."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output directory (default: ERA_BUILD_DIR or ../era-builds/dist)")
    parser.add_argument("--cache", type=Path, help="reuse and fill this folder with downloaded wheels")
    parser.add_argument(
        "--platform",
        choices=PLATFORMS,
        help="ship only this platform's dependency wheels; without it the bundle is universal",
    )
    args = parser.parse_args()
    version = read_version(layout.ROOT)
    out = args.out.resolve()
    base = stage_name(version, args.platform)
    stage = out / base
    archive = out / f"{base}.zip"
    if stage.exists() or archive.exists():
        parser.error(f"{stage} or {archive} already exists; remove it first")
    out.mkdir(parents=True, exist_ok=True)
    epoch = source_date_epoch()
    try:
        stage.mkdir()
        stage_files(stage)
        build_wheel(stage, epoch)
        fetch_wheelhouses(stage, args.cache.resolve() if args.cache else None, args.platform)
        write_manifest(stage, args.platform)
        verify(stage)
        pack(stage, archive, epoch)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        archive.unlink(missing_ok=True)
        raise
    print(json.dumps({"bundle": str(stage), "archive": str(archive), "version": version, "platform": args.platform}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
