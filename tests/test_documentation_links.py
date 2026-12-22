"""Verify the guides in both the checkout and the decompressed kit."""

from pathlib import Path
import re
from urllib.parse import unquote


def test_local_guide_links():
    root = Path(__file__).resolve().parents[1]
    paths = [*root.glob("*.md"), *(root / "docs").rglob("*.md"), *(root / "skills").rglob("*.md")]
    for doc in paths:
        for destination in re.findall(r"\]\(([^)]+)\)", doc.read_text("utf8")):
            relative = destination.split("#")[0].strip("<>")
            if relative and ":" not in relative:
                assert (doc.parent / unquote(relative)).exists(), (doc, relative)
    scripts = root / "bundle" if (root / "bundle").is_dir() else root
    for name in ("mlspace_preflight.py", "mlspace_backup.py", "install.py"):
        assert (scripts / name).is_file()
