"""Which repository files make up the distribution and where they land in the unpacked bundle."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]

# Directories copied as they are. The release tooling itself is not shipped.
DIRECTORIES = ("assets", "era_bundle", "src", "tests", "tools", "docs", "skills", "requirements", ".github", "examples")
EXCLUDED_DIRECTORIES = ("tools/release",)
# Files that sit in the root of a checkout and of the unpacked bundle, including the
# thin entry-point stubs (install.py and friends live at the root since the old
# bundle/ staging directory was folded into it).
ROOT_FILES = (
    ".gitignore",
    ".pre-commit-config.yaml",
    "pyproject.toml",
    "README.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES.md",
    "install.py",
    "mlspace_backup.py",
    "mlspace_preflight.py",
)
NOT_SHIPPED = {
    ".git",
    ".venv",
    "dist",
    "build",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "MANIFEST.in",
    "proof.json",
    "junit.xml",
    "artifact",
    "artifacts",
}
# Entries produced for the bundle rather than stored in the checkout.
GENERATED = ("wheels", "dependencies", "BUNDLE_CONTENTS.json")
CACHE_PARTS = {"__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"}


LOCAL_PATTERNS = (
    "build",
    "dist",
    ".env",
    ".env.*",
    ".venv",
    "venv",
    ".idea",
    ".vscode",
    ".ds_store",
    "thumbs.db",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    ".pgpass",
    "*.log",
    "*.dump",
    "*.sql",
    "*.backup",
    "*.db",
    "*.sqlite*",
    "*.tmp",
    "*.bak",
    "*.swp",
    "*~",
    "*.zip",
    "*.whl",
    "*.tar.gz",
    ".coverage*",
    "htmlcov",
    ".tox",
    ".nox",
    ".hypothesis",
    ".cache",
    "backups",
    "dumps",
    "internal",
    "scratch",
)


def local_only(name: str) -> bool:
    """Identify local artifacts even when building outside a Git checkout."""
    return any(fnmatchcase(name.lower(), pattern) for pattern in LOCAL_PATTERNS)


def excluded(relative: PurePosixPath) -> bool:
    """Caches, bytecode, build metadata and the release tooling are never part of the bundle."""
    if any(local_only(part) or part in CACHE_PARTS or part.endswith(".egg-info") for part in relative.parts):
        return True
    if relative.suffix in {".pyc", ".pyo"}:
        return True
    text = relative.as_posix()
    return any(text == name or text.startswith(name + "/") for name in EXCLUDED_DIRECTORIES)


def files(root: Path = ROOT) -> dict[str, Path]:
    """Map every bundle path (POSIX, relative to the bundle root) to its file in the checkout."""
    mapping: dict[str, Path] = {}

    def add(target: str, source: Path) -> None:
        if target in mapping:
            raise ValueError(f"bundle path claimed twice: {target}")
        mapping[target] = source

    for name in ROOT_FILES:
        add(name, root / name)
    for directory in DIRECTORIES:
        for source in sorted((root / directory).rglob("*")):
            relative = PurePosixPath(source.relative_to(root).as_posix())
            if source.is_file() and not excluded(relative):
                add(relative.as_posix(), source)
    return mapping


def unaccounted(root: Path = ROOT) -> list[str]:
    """Top-level entries that are neither shipped nor deliberately left out."""
    known = set(ROOT_FILES) | set(DIRECTORIES) | NOT_SHIPPED | set(GENERATED)
    return sorted(entry.name for entry in root.iterdir() if not local_only(entry.name) and entry.name not in known and not entry.name.endswith(".egg-info"))
