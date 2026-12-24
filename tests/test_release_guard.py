"""Run the release decision locally with synthetic jobs and an inert ZIP. No publication."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tomllib
import zipfile

import pytest

from era.hosts.owner_upgrade import upgrade_matrix
from tools import release_guard as gate

ROOT = Path(__file__).resolve().parents[1]


def test_release_docs_match_package_version():
    # The 0.1.2.1 hotfix ships the original 0.1.2 READMEs in both languages.
    overview = "0.1.2" if gate.VERSION == "0.1.2.1" else gate.VERSION
    for name in ("README.md", "docs/ru/README.md"):
        assert (ROOT / name).read_text(encoding="utf8").splitlines()[0] == f"# Era {overview}"
    assert f"era-{overview}.zip" in (ROOT / "README.md").read_text(encoding="utf8")
    for name in ("docs/en/CHANGELOG.md", "docs/ru/CHANGELOG.md"):
        assert (ROOT / name).read_text(encoding="utf8").splitlines()[0] == f"# Era {gate.VERSION}"
    for name in ("docs/en/getting-started.md", "docs/ru/INSTALL.md"):
        guide = (ROOT / name).read_text(encoding="utf8")
        assert f"era-{gate.VERSION}.zip" in guide
        assert f"cd ../era-builds/dist/era-{gate.VERSION}\n" in guide


def test_initial_release_upgrade_matrix_matches_cli():
    matrix = upgrade_matrix()
    assert matrix["target"] == gate.VERSION
    assert matrix["postgresql"] == {}
    assert not matrix["sqlite_conversion"]
    code = "import sys; sys.path.insert(0,'src'); from era.hosts.owner_upgrade import main; main()"
    proc = subprocess.run([sys.executable, "-B", "-c", code, "--matrix"], cwd=ROOT, text=True, capture_output=True, check=True)
    assert json.loads(proc.stdout) == matrix
    assert tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]["requires-python"] == ">=3.12,<3.13"


@pytest.fixture
def prepared(tmp_path):
    archive = tmp_path / f"era-{gate.VERSION}.zip"
    files = {"wheels/" + gate.WHEEL: b"synthetic", "src/era/_version.py": (ROOT / "src/era/_version.py").read_bytes()}
    with zipfile.ZipFile(archive, "w") as kit:
        for name, data in files.items():
            kit.writestr(name, data)
        records = [dict(path=k, sha256=hashlib.sha256(v).hexdigest()) for k, v in files.items()]
        kit.writestr("BUNDLE_CONTENTS.json", json.dumps(dict(schema="era-external-package-v1", version=gate.VERSION, entries=records)))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    Path(f"{archive}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    binding = gate.candidate(archive, "1" * 40, digest)
    for check in gate.REQUIRED:
        proof = tmp_path / f"proof-{check}" / "proof.json"
        proof.parent.mkdir()
        proof.write_text(json.dumps(gate.evidence(binding, check, "success")), encoding="ascii")
    return binding, archive


@pytest.mark.parametrize("check", ["lint", "integration", "linux-x64", "windows-x64", "macos-arm64"])
@pytest.mark.parametrize("broken", ["missing", "failure", "skipped", "cancelled", "wrong_commit", "wrong_digest"])
def test_any_unproven_check_stops_release(prepared, tmp_path, check, broken):
    binding, _ = prepared
    path = tmp_path / f"proof-{check}" / "proof.json"
    if broken == "missing":
        path.unlink()
    else:
        data = json.loads(path.read_bytes())
        if broken in ("wrong_commit", "wrong_digest"):
            data["commit" if broken == "wrong_commit" else "zip_sha256"] = "0" * 64
        else:
            with pytest.raises(ValueError, match="incomplete_check"):
                gate.evidence(binding, check, broken)
            data["result"] = broken
        path.write_text(json.dumps(data), encoding="ascii")
    with pytest.raises(ValueError, match="invalid_proof"):
        gate.validate(binding, tmp_path, "v" + gate.VERSION)


def test_dry_release_and_replaced_archive(prepared, tmp_path):
    binding, archive = prepared
    gate.validate(binding, tmp_path, "v" + gate.VERSION)
    with pytest.raises(ValueError, match="tag_version"):
        gate.validate(binding, tmp_path, "v0.0.1")
    with archive.open("ab") as stream:
        stream.write(b"alteration")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    Path(f"{archive}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    with pytest.raises(ValueError, match="artifact_digest"):
        gate.candidate(archive, binding["commit"], binding["zip_sha256"])


def test_private_route_and_tag_must_be_live():
    gate.check_publication(True, "abc", "abc")
    with pytest.raises(ValueError, match="release_tag_moved"):
        gate.check_publication(True, "xyz", "abc")
    for result in (False, None, "true", 1):
        with pytest.raises(ValueError, match="private_reporting_unavailable"):
            gate.check_publication(result, "abc", "abc")
