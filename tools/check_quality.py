"""Run the same source checks locally, in pre-commit, and in CI.

ruff, mypy and import-linter read their configuration from pyproject.toml.
"""

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
from import_graph import cross_package_edges, cyclic_edges
from source_inventory import audit
from access_boundaries import direct_access

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "era"
HOSTS = {"desktop_session", "desktop_expiry", "terminal_host", "publication_hold"}


def cycles():
    """Allow only the recorded cycles, and none that joins two packages."""
    known = set((ROOT / "tools/known_cyclic_imports.txt").read_text(encoding="utf-8").splitlines())
    edges = cyclic_edges(PACKAGE)
    if crossing := cross_package_edges(PACKAGE, edges):
        raise SystemExit("Cyclic imports across package boundaries:\n" + "\n".join(sorted(crossing)))
    if added := edges - known:
        raise SystemExit("New cyclic dependencies:\n" + "\n".join(sorted(added)))


def host_privates():
    for name in sorted(HOSTS):
        tree = ast.parse((PACKAGE / "hosts" / f"{name}.py").read_bytes())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"_event", "_lock", "_sid"}:
                raise SystemExit(f"{name}:{node.lineno} accesses private member {node.attr}")


def main():
    cycles()
    host_privates()
    if access := direct_access(PACKAGE):
        raise SystemExit("Direct resource access outside the adapters:\n" + "\n".join(sorted(access.elements())))
    missing, coverage, duplicate_blocks = audit(PACKAGE)
    if missing:
        raise SystemExit("Missing type or API documentation:\n" + "\n".join(sorted(missing)))
    print(json.dumps({"coverage": coverage, "duplicate_statement_blocks": list(duplicate_blocks.values())}))
    subprocess.run([sys.executable, "-m", "ruff", "check", "--no-cache"], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "-m", "ruff", "format", "--no-cache", "--check"], cwd=ROOT, check=True)
    # Analyse the checkout, not an installed copy of the package.
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))}
    subprocess.run(
        [sys.executable, "-c", "from importlinter.cli import lint_imports_command; lint_imports_command()", "--no-cache"], cwd=ROOT, env=env, check=True
    )
    subprocess.run([sys.executable, "tools/check_all_types.py"], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
