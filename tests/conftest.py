"""Pytest configuration and shared fixtures for Era tests."""

import sys
from pathlib import Path

# Add the src directory to sys.path so imports like `from era.foundation...` work.
SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if SRC_DIR.is_dir() and str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# Determine the project root from the repo location
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Ensure the package is importable
# We also add the project root since pyproject.toml may reference it
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
