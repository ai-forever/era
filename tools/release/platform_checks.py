"""Tests for the platform-only release bundles built by tools/release.

The build runs pip against PyPI and needs setuptools, so these tests never run it:
the wheelhouse filter is checked directly, and already built bundles in the output directory are
checked for their dependency wheels after the universal and three platform builds.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RELEASE_TOOLS = PROJECT_ROOT / "tools" / "release"
RUNTIME_LOCK = PROJECT_ROOT / "requirements" / "runtime.lock"
PLATFORMS = ("macos-arm64", "linux-x86_64", "windows-x64")
PURE_WHEEL = "alembic-1.20.1-py3-none-any.whl"
NATIVE_WHEELS = {
    "windows-x64": ("cffi-2.1.1-cp312-cp312-win_amd64.whl", "pywin32-312-cp312-cp312-win_amd64.whl"),
    "macos-arm64": ("cffi-2.1.1-cp312-cp312-macosx_11_0_arm64.whl",),
    "linux-x86_64": (
        "cffi-2.1.1-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
        "cryptography-50.0.2-cp311-abi3-manylinux_2_34_x86_64.whl",
    ),
}


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, RELEASE_TOOLS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


wheelhouse = _load("wheelhouse")
build = _load("build")
compare = _load("compare")


def _built(platform: str | None) -> Path:
    """The built bundle in the output directory for a platform, or the universal one when platform is None."""
    return build.DEFAULT_OUT / build.stage_name(build.VERSION, platform)


def test_every_platform_has_its_own_route() -> None:
    assert set(wheelhouse.PLATFORMS) == set(PLATFORMS)
    assert len(wheelhouse.PLATFORMS) == len(PLATFORMS)
    assert set(wheelhouse.select()) == set(PLATFORMS)
    for platform in PLATFORMS:
        routes = wheelhouse.select(platform)
        assert list(routes) == [platform]
        assert routes[platform] == wheelhouse.ROUTES[platform]
    with pytest.raises(ValueError):
        wheelhouse.select("windows-arm64")


def test_pure_python_wheel_ships_with_every_platform() -> None:
    assert wheelhouse.wheel_platforms(PURE_WHEEL) == {"any"}
    for platform in (None, *PLATFORMS):
        assert wheelhouse.wanted(PURE_WHEEL, platform) is True


@pytest.mark.parametrize("platform", PLATFORMS)
def test_native_wheel_ships_only_with_its_platform(platform: str) -> None:
    for wheel in NATIVE_WHEELS[platform]:
        assert wheelhouse.wanted(wheel, platform) is True
        for other in PLATFORMS:
            if other != platform:
                assert wheelhouse.wanted(wheel, other) is False
        assert wheelhouse.wanted(wheel) is True


@pytest.mark.parametrize("platform", PLATFORMS)
def test_wanted_keeps_only_the_platform_tags(platform: str) -> None:
    """A platform bundle takes its own tags and pure Python wheels, nothing from the other two."""
    tags = set(wheelhouse.ROUTES[platform]["platforms"])
    for other in PLATFORMS:
        if other == platform:
            continue
        for tag in wheelhouse.ROUTES[other]["platforms"]:
            assert wheelhouse.wanted(f"pack_bin-1.0-cp312-cp312-{tag}.whl", platform) is False
    for tag in tags:
        assert wheelhouse.wanted(f"pack_bin-1.0-cp312-cp312-{tag}.whl", platform) is True
    assert wheelhouse.wanted("pack_bin-1.0-py3-none-any.whl", platform) is True
    # The Linux route is made of manylinux tags only, so the bare linux tag never matches.
    assert wheelhouse.wanted("pack_bin-1.0-cp312-cp312-linux_x86_64.whl", platform) is False


def test_platform_build_names_and_manifest() -> None:
    assert build.stage_name("1.2.3", None) == "era-1.2.3"
    for platform in PLATFORMS:
        assert build.stage_name("1.2.3", platform) == f"era-1.2.3-{platform}"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_download_plan_matches_inventory(platform, monkeypatch, tmp_path):
    requested = []

    def capture(requirements, destination, flags):
        requested.extend(pin.partition("==")[0].lower().replace("-", "_") for pin in requirements)

    monkeypatch.setattr(wheelhouse, "download", capture)
    wheelhouse.runtime_wheels(RUNTIME_LOCK, tmp_path, platform)
    expected = wheelhouse.missing_locked(tmp_path, RUNTIME_LOCK.with_name("wheels.json"), platform)
    assert sorted(requested) == sorted(name.partition("-")[0].lower() for name in expected)
    assert "tzdata" in requested
    assert ("pywin32" in requested) == (platform == "windows-x64")


def test_shared_cache_refills_missing_pure_wheel(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    wheels = cache / "dependencies"
    wheels.mkdir(parents=True)
    name = "tzdata-2026.6-py2.py3-none-any.whl"

    digest = hashlib.sha256(b"").hexdigest()
    monkeypatch.setattr(build.wheelhouse, "locked_hashes", lambda path: {name: digest})
    downloads = []

    def fetch(lock, destination, platform):
        downloads.append(platform)
        (destination / name).touch()

    monkeypatch.setattr(build.wheelhouse, "runtime_wheels", fetch)
    for index, target in enumerate(("linux-x86_64", "macos-arm64", "linux-x86_64")):
        if index == 2:
            (wheels / name).unlink()
        stage = tmp_path / str(index)
        build.fetch_wheelhouses(stage, cache, target)
        assert (stage / "dependencies" / name).is_file()
    assert downloads == ["linux-x86_64", "linux-x86_64"]


def test_lock_has_a_windows_only_pin() -> None:
    """pywin32 is pinned for Windows alone, so it must never reach the other platform bundles."""
    pins = wheelhouse.pins(RUNTIME_LOCK)
    assert any(pin.startswith("pywin32==") for pin in pins)
    for platform in ("macos-arm64", "linux-x86_64"):
        assert not any(pin.startswith("pywin32==") for pin in wheelhouse.pins(RUNTIME_LOCK, wheelhouse.ROUTES[platform]["sys_platform"]))
    assert any(pin.startswith("pywin32==") for pin in wheelhouse.pins(RUNTIME_LOCK, wheelhouse.ROUTES["windows-x64"]["sys_platform"]))


@pytest.mark.parametrize("platform", PLATFORMS)
def test_built_platform_bundle_ships_only_its_own_wheels(platform: str) -> None:
    bundle = _built(platform)
    assert (bundle / "dependencies").is_dir(), f"missing {platform} bundle at {bundle}"
    assert compare.bundle_platform(bundle) == platform
    wheels = [path.name for path in (bundle / "dependencies").glob("*.whl")]
    assert wheels
    assert all(wheelhouse.wanted(name, platform) for name in wheels)
    assert all(wheelhouse.wanted(name) for name in wheels)
    assert compare.lock_coverage(bundle, PROJECT_ROOT, platform) == []


def test_built_universal_bundle_carries_every_platform() -> None:
    bundle = _built(None)
    assert (bundle / "dependencies").is_dir(), f"missing universal bundle at {bundle}"
    assert compare.bundle_platform(bundle) is None
    wheels = [path.name for path in (bundle / "dependencies").glob("*.whl")]
    for platform in PLATFORMS:
        for wheel in NATIVE_WHEELS[platform]:
            assert wheel in wheels
    assert compare.lock_coverage(bundle, PROJECT_ROOT) == []


def test_built_bundle_manifest_matches_its_platform() -> None:
    for platform in (None, *PLATFORMS):
        bundle = _built(platform)
        manifest = bundle / "BUNDLE_CONTENTS.json"
        assert manifest.is_file(), f"no built bundle for {platform}"
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
        assert recorded.get("platform") == platform


@pytest.mark.parametrize("platform", PLATFORMS)
def test_installer_rejects_a_platform_bundle_on_the_wrong_host(platform: str) -> None:
    """A platform bundle only ships that platform's wheels; installing it elsewhere must
    fail here, with a clear reason, rather than deep inside a later `pip install`."""
    bundle = _built(platform)
    assert (bundle / "BUNDLE_CONTENTS.json").is_file(), f"missing {platform} bundle at {bundle}"
    sys.path.insert(0, str(PROJECT_ROOT))
    from era_bundle import integrity

    integrity.verify(bundle)  # no host given: build-time use, never rejected
    integrity.verify(bundle, host=platform)  # the matching host
    for other in PLATFORMS:
        if other == platform:
            continue
        with pytest.raises(ValueError, match="bundle_platform_mismatch"):
            integrity.verify(bundle, host=other)


def test_installer_accepts_a_universal_bundle_on_any_host() -> None:
    bundle = _built(None)
    assert (bundle / "BUNDLE_CONTENTS.json").is_file(), f"missing universal bundle at {bundle}"
    sys.path.insert(0, str(PROJECT_ROOT))
    from era_bundle import integrity

    for host in (None, *PLATFORMS):
        integrity.verify(bundle, host=host)


def test_compare_reports_an_unsupported_manifest_platform_cleanly(tmp_path) -> None:
    """A platform string tools/release don't recognise (an older bundle, a newer build tool,
    a corrupted manifest, ...) must land in the ordinary "problems" report from the actual
    `compare.py` entry point, not surface as an unhandled ValueError from wanted()/select()
    reached through locked_wheels() before lock_coverage()'s own, already-correct check."""
    (tmp_path / "BUNDLE_CONTENTS.json").write_text(json.dumps({"platform": "windows-arm64"}), encoding="utf-8")
    result = subprocess.run([sys.executable, str(RELEASE_TOOLS / "compare.py"), str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stderr == ""
    assert json.loads(result.stdout)["problems"] == ["unsupported platform: 'windows-arm64'; expected one of: " + ", ".join(wheelhouse.PLATFORMS)]
