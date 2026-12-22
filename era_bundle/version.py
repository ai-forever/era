"""The one version of the distribution, read from the package source without importing it."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent


def read_version(root: Path = ROOT) -> str:
    """Return __version__ from src/era/_version.py below the checkout or unpacked bundle root."""
    text = (Path(root) / "src" / "era" / "_version.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"\s*$', text, re.MULTILINE)
    if not match:
        raise ValueError("version_not_found")
    return match[1]


VERSION = read_version()
WHEEL = f"era_terminal-{VERSION}-py3-none-any.whl"
