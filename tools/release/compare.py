"""Check a built bundle against the checkout it came from.

    python tools/release/compare.py ../era-builds/dist/era-<version> [--platform PLATFORM] [--wheelhouse REFERENCE_ROOT]

Everything except the manifest is compared: shipped files byte for byte, the built wheel against
src/era, and the downloaded dependency wheels against requirements/wheels.json (the committed
lock of exact file names and SHA-256). --wheelhouse additionally compares against another
checkout's own dependencies/ folder, when one is available as a second, independent reference.
A platform bundle is compared with that platform's wheels only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout  # noqa: E402
import wheelhouse  # noqa: E402

sys.path.insert(0, str(layout.ROOT))
from era_bundle.platforms import PLATFORMS  # noqa: E402
from era_bundle.integrity import MANIFEST  # noqa: E402
from era_bundle.version import VERSION, WHEEL  # noqa: E402

GENERATED_DIRECTORIES = ("wheels", "dependencies")


def digest(path: Path) -> str:
    """SHA-256 of one file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def shipped_files(bundle: Path, root: Path) -> list[str]:
    """Compare every shipped file of the checkout with its copy in the bundle."""
    problems = []
    expected = layout.files(root)
    for name, source in expected.items():
        copy = bundle / name
        if not copy.is_file():
            problems.append(f"missing in bundle: {name}")
        elif copy.read_bytes() != source.read_bytes():
            problems.append(f"differs from checkout: {name}")
    present = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file()}
    allowed = set(expected) | {MANIFEST}
    for name in sorted(present - allowed):
        if name.split("/")[0] not in GENERATED_DIRECTORIES:
            problems.append(f"not in the checkout: {name}")
    return problems


def wheel_content(bundle: Path, root: Path) -> list[str]:
    """The built wheel must carry exactly the files of src/era and matching metadata."""
    wheel = bundle / "wheels" / WHEEL
    if not wheel.is_file():
        return [f"missing wheel {WHEEL}"]
    problems = []
    with zipfile.ZipFile(wheel) as archive:
        members = {n: archive.read(n) for n in archive.namelist() if not n.endswith("/")}
        package = {}
        for name, data in members.items():
            if name.startswith("era/"):
                package[name] = data
        source = {}
        for path in sorted((root / "src" / "era").rglob("*")):
            relative = PurePosixPath(path.relative_to(root / "src").as_posix())
            if path.is_file() and not layout.excluded(relative):
                source[relative.as_posix()] = path.read_bytes()
        for name in sorted(source.keys() - package.keys()):
            problems.append(f"wheel lacks {name}")
        for name in sorted(package.keys() - source.keys()):
            problems.append(f"wheel has extra {name}")
        for name in sorted(source.keys() & package.keys()):
            if source[name] != package[name]:
                problems.append(f"wheel differs: {name}")
        metadata = members.get(f"era_terminal-{VERSION}.dist-info/METADATA", b"").decode("utf-8").replace("\r\n", "\n")
        if f"\nVersion: {VERSION}\n" not in "\n" + metadata:
            problems.append("wheel metadata does not carry the bundle version")
        if metadata.partition("\n\n")[2].strip() != (root / "README.md").read_text(encoding="utf-8").strip():
            problems.append("wheel description differs from README.md")
        license_path = f"era_terminal-{VERSION}.dist-info/licenses/LICENSE"
        if members.get(license_path) != (root / "LICENSE").read_bytes():
            problems.append("wheel license missing or different")
        runtime = {re.sub(r"[-_.]+", "-", p.split("==")[0].strip()).lower() for p in wheelhouse.pins(root / "requirements" / "runtime.lock")}
        requires = {re.sub(r"[-_.]+", "-", m.split("==")[0].strip()).lower() for m in re.findall(r"^Requires-Dist: (\S+==\S+)", metadata, re.MULTILINE)}
        if requires != runtime:
            problems.append("wheel dependencies differ from requirements/runtime.lock")
    return problems


def folder_hashes(folder: Path) -> dict[str, str]:
    """File name to SHA-256 for one wheelhouse folder."""
    return {p.name: digest(p) for p in sorted(folder.glob("*.whl"))}


def locked_wheels(bundle: Path, root: Path, platform: str | None = None) -> list[str]:
    """The dependency wheels must match requirements/wheels.json exactly: same names, same bytes."""
    want = {name: value for name, value in wheelhouse.locked_hashes(root / "requirements" / "wheels.json").items() if wheelhouse.wanted(name, platform)}
    have = {name: value for name, value in folder_hashes(bundle / "dependencies").items() if wheelhouse.wanted(name, platform)}
    problems = [f"dependencies: missing {name}" for name in sorted(want.keys() - have.keys())]
    problems += [f"dependencies: unexpected {name}" for name in sorted(have.keys() - want.keys())]
    problems += [f"dependencies: different bytes {name}" for name in sorted(have.keys() & want.keys()) if have[name] != want[name]]
    return problems


def reference_wheelhouse(bundle: Path, reference: Path, platform: str | None = None) -> list[str]:
    """When a second checkout is given, its own dependencies/ must match the bundle's too."""
    problems = []
    have = {name: value for name, value in folder_hashes(bundle / "dependencies").items() if wheelhouse.wanted(name, platform)}
    want = {name: value for name, value in folder_hashes(reference / "dependencies").items() if wheelhouse.wanted(name, platform)}
    for name in sorted(want.keys() - have.keys()):
        problems.append(f"dependencies: missing {name}")
    for name in sorted(have.keys() - want.keys()):
        problems.append(f"dependencies: unexpected {name}")
    for name in sorted(have.keys() & want.keys()):
        if have[name] != want[name]:
            problems.append(f"dependencies: different bytes {name}")
    return problems


def bundle_platform(bundle: Path) -> str | None:
    """The platform recorded in the bundle manifest; None for a universal bundle."""
    manifest_path = bundle / MANIFEST
    if not manifest_path.is_file():
        return None
    return json.loads(manifest_path.read_text(encoding="utf-8")).get("platform")


def lock_coverage(bundle: Path, root: Path, platform: str | None = None) -> list[str]:
    """Without a reference: every pin must have a wheel for each platform the bundle ships."""
    problems = []
    wheels = [p.name for p in (bundle / "dependencies").glob("*.whl")]
    if platform is not None and platform not in wheelhouse.ROUTES:
        return [f"unsupported platform: {platform!r}; expected one of: {', '.join(PLATFORMS)}"]
    for route, spec in wheelhouse.select(platform).items():
        for pin in wheelhouse.pins(root / "requirements" / "runtime.lock", spec["sys_platform"]):
            name, version = (part.strip() for part in pin.split("=="))
            prefix = f"{name.replace('-', '_')}-{version}-".lower()
            if not any(w.lower().startswith(prefix) for w in wheels):
                problems.append(f"{route}: no wheel for {pin}")
    return problems


def main() -> int:
    """Print the differences between a bundle and its checkout; the exit status is 1 if there are any."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--wheelhouse", type=Path, help="a second checkout whose dependencies/ folder is an additional reference")
    parser.add_argument("--platform", choices=PLATFORMS, help="check this platform's wheels instead of the manifest's")
    parser.add_argument("--root", type=Path, default=layout.ROOT)
    args = parser.parse_args()
    bundle, root = args.bundle.resolve(), args.root.resolve()
    platform = args.platform or bundle_platform(bundle)
    if platform is not None and platform not in wheelhouse.ROUTES:
        # An unrecognised platform recorded in the manifest (for example by a newer build
        # tool, or a corrupted one) must end up in the same "problems" report as every
        # other check here, not as an unhandled ValueError from locked_wheels/wanted.
        problems = [f"unsupported platform: {platform!r}; expected one of: {', '.join(PLATFORMS)}"]
    else:
        problems = shipped_files(bundle, root) + wheel_content(bundle, root) + locked_wheels(bundle, root, platform)
        if args.wheelhouse:
            problems += reference_wheelhouse(bundle, args.wheelhouse.resolve(), platform)
        problems += lock_coverage(bundle, root, platform)
    print(json.dumps({"bundle": str(bundle), "files_compared": len(layout.files(root)), "problems": problems}, indent=2, ensure_ascii=False))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
