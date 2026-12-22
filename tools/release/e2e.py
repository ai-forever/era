"""Install the built ZIP the way a user does and prove that it works on this machine.

    python tools/release/e2e.py ../era-builds/dist/era-<version>.zip [--target linux-x64|windows-x64|macos-arm64] [--work DIR]

Steps: unpack, `install.py --check`, offline installation into a new venv, then
`doctor --offline`. Runs on Windows x64, macOS arm64 and Linux x86-64 with CPython 3.12.
--target only asserts that this host matches the platform a CI matrix leg claims to cover;
it never changes which wheels install.py selects (pip does that from the host's own tags).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

TARGETS = {
    "linux-x86_64": lambda: sys.platform == "linux" and platform.machine().lower() in {"x86_64", "amd64"},
    "linux-x64": lambda: sys.platform == "linux" and platform.machine().lower() in {"x86_64", "amd64"},
    "windows-x64": lambda: sys.platform == "win32" and platform.machine().lower() in {"amd64", "x86_64"},
    "macos-arm64": lambda: sys.platform == "darwin" and platform.machine().lower() in {"arm64", "aarch64"},
}


def run(command: list[str], cwd: Path, **options) -> subprocess.CompletedProcess:
    """Run one step, echoing the command; a failure stops the whole check."""
    print("+", " ".join(command), flush=True)
    return subprocess.run(command, cwd=cwd, check=True, **options)


def unpack(archive: Path, destination: Path) -> None:
    """Unpack the ZIP into an empty folder, refusing members that would leave it."""
    root = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            if not (root / name).resolve().is_relative_to(root):
                raise SystemExit(f"unsafe member in archive: {name}")
        bundle.extractall(destination)


def main() -> int:
    """Run the end-to-end check and print a JSON summary."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--target", choices=sorted(TARGETS), help="assert this host matches a CI matrix leg's platform")
    parser.add_argument("--work", type=Path, help="new empty folder for the unpacked bundle, venv and memory")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 12):
        parser.error("run with CPython 3.12, the version the bundled wheels target")
    if args.target and not TARGETS[args.target]():
        parser.error(f"this host ({sys.platform}/{platform.machine()}) does not match --target {args.target}")
    work = args.work.resolve() if args.work else Path(tempfile.mkdtemp(prefix="era-e2e-"))
    if work.exists() and any(work.iterdir()):
        parser.error("--work must be new or empty")
    bundle, venv, memory = work / "bundle", work / "venv", work / "memory"
    work.mkdir(parents=True, exist_ok=True)
    unpack(args.archive, bundle)
    env = {**os.environ, "PYTHONUTF8": "1"}
    python = [sys.executable, "-I", "-B"]
    run(python + ["install.py", "--check"], bundle, env=env)
    installation = run(
        python
        + [
            "install.py",
            "--json",
            "--venv",
            str(venv),
            "--data-root",
            str(memory),
            "--namespace",
            "e2e",
            "--backend",
            "openrouter",
            "--fa-model",
            "ci/fa",
            "--worker-model",
            "ci/worker",
        ],
        bundle,
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    if json.loads(installation.stdout)["status"] != "installed":
        raise SystemExit("installer did not confirm installation")
    interpreter = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    report = json.loads(
        run(
            [
                str(interpreter),
                "-I",
                "-B",
                "-m",
                "era.hosts.terminal_cli",
                "doctor",
                "--offline",
                "--check-mcp",
                "--config",
                str(memory / "owner-session.json"),
            ],
            bundle,
            env=env,
            capture_output=True,
            text=True,
        ).stdout
    )
    if (
        report["status"] != "OFFLINE_VALIDATED"
        or not report["mcp_import_ready"]
        or report["package"]["status"] != "verified"
        or not report["package"]["python_module_inventory_checked"]
        or not report["dependencies"]["verified"]
    ):
        raise SystemExit("doctor did not validate the installation:\n" + json.dumps(report, indent=2))
    print(json.dumps({"status": "ok", "work": str(work), "target": args.target, "doctor": report["status"]}))
    if not args.work:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
