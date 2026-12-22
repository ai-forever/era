"""List direct database connections and process-environment reads in domain code."""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

DATABASE = "era.storage.database"


def direct_access(package: Path) -> Counter[str]:
    """Count call sites per containing definition, resolving local and absolute import aliases."""
    events: Counter[str] = Counter()
    for path in sorted(package.rglob("*.py")):
        rel = path.relative_to(package).with_suffix("")
        module = ".".join(rel.parts)
        tree = ast.parse(path.read_bytes())
        aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    aliases[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    # Resolve relative imports from this file's package, e.g. `from ..storage import database`.
                    anchor = ["era", *rel.parts[:-1]]
                    anchor = anchor[: len(anchor) - node.level + 1]
                    source = ".".join(anchor + ([node.module] if node.module else []))
                else:
                    source = node.module or ""
                if source in {"os", "psycopg", "era.storage", "era.storage.pg", DATABASE}:
                    for alias in node.names:
                        aliases[alias.asname or alias.name] = f"{source}.{alias.name}"

        def qualified(expr: ast.AST) -> str:
            if isinstance(expr, ast.Name):
                return aliases.get(expr.id, expr.id)
            if isinstance(expr, ast.Attribute):
                return qualified(expr.value) + "." + expr.attr
            return ""

        def walk(node: ast.AST, scope: str) -> None:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = scope + "." + node.name
            kind = ""
            if isinstance(node, ast.Call):
                target = qualified(node.func)
                if target in {DATABASE + ".connect", "psycopg.connect", "era.storage.pg.checkout"}:
                    kind = "storage " + target
                elif target in {"os.getenv", "os.environ.get", "os.environ.copy", "os.environ.items"}:
                    kind = "environment " + target
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and qualified(node.value) == "os.environ":
                kind = "environment os.environ[]"
            if kind:
                # The adapters may take a process snapshot. Storage may open
                # connections. Keep the remaining exceptions visible.
                base = rel.parts[-1]
                allowed_storage = rel.parts[0] == "storage"
                allowed_environment = base in {
                    "config",
                    "codex_environment",
                    "terminal_cli",
                    "terminal_chat",
                    "terminal_codex_hooks",
                    "desktop_session",
                    "model_transport",
                    "owner_stage_cli",
                    "network",
                    "skill_setup",
                    "pg",  # era.storage.pg.settings_from_env/get_pool: the Postgres connection config, like `config`
                    "env",  # storage/migrations/env.py: Alembic's required module name, reads ERA_PG_SCHEMA
                }
                # The MCP factory accepts the output cap once when the stdio service starts.
                allowed_environment |= scope == "hosts.terminal_mcp.create_mcp_app"
                if not (kind.startswith("storage") and allowed_storage or kind.startswith("environment") and allowed_environment):
                    events[f"{scope} {kind}"] += 1
            for child in ast.iter_child_nodes(node):
                walk(child, scope)

        walk(tree, module)
    return events


def require_no_new_access(package: Path, baseline: Path) -> None:
    """Reject new domain dependencies and allow removing historical call sites."""
    current = direct_access(package)
    approved = Counter(baseline.read_text("utf-8").splitlines())
    added = current - approved
    if added:
        raise ValueError("New direct resource access:\n" + "\n".join(sorted(added.elements())))
