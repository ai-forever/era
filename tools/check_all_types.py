"""Check the entire package and the configured tools on both supported mypy targets."""

from importlib.metadata import version
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("linux", "win32")


def main() -> None:
    """Require the pinned checker and fail on any diagnostic."""
    pin = re.search(r"^mypy==(\S+)", (ROOT / "requirements/dev.txt").read_text("utf-8"), re.M)
    if pin is None or version("mypy") != pin.group(1):
        raise RuntimeError("Install the mypy version pinned in requirements/dev.txt")
    env = os.environ.copy()
    env.pop("MYPYPATH", None)
    for platform in TARGETS:
        print(f"Checking types for {platform}", flush=True)
        subprocess.run(
            [sys.executable, "-m", "mypy", "--platform", platform, "--cache-dir", f".mypy_cache/{platform}"],
            cwd=ROOT,
            env=env,
            check=True,
        )


if __name__ == "__main__":
    main()
