"""Identify package-local import edges that participate in a dependency cycle."""

import ast
from pathlib import Path


def cross_package_edges(root: Path, edges: set[str]) -> set[str]:
    """Find cyclic imports joining two packages, including imports of package initializers."""
    packages = {"era." + ".".join(p.parent.relative_to(root).parts) for p in root.rglob("__init__.py") if p.parent != root}

    def owner(module: str) -> str:
        return module if module == "era" or module in packages else module.rpartition(".")[0]

    crossing = set()
    for entry in edges:
        source, target = entry.split(" -> ")
        if owner(source) != owner(target):
            crossing.add(entry)
    return crossing


def cyclic_edges(root: Path) -> set[str]:
    sources = {}
    for path in root.rglob("*.py"):
        parts = path.relative_to(root).with_suffix("").parts
        name = ".".join(("era", *parts))
        if name.endswith(".__init__"):
            name = name.removesuffix(".__init__")
        sources[name] = path
    graph: dict[str, set[str]] = {name: set() for name in sources}
    for name, path in sources.items():
        package = name if path.stem == "__init__" else name.rpartition(".")[0]
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    prefix = ".".join(package.split(".")[: len(package.split(".")) - node.level + 1])
                    base = ".".join(part for part in (prefix, base) if part)
                targets = [base, *(base + "." + a.name for a in node.names)]
            else:
                continue
            graph[name].update(t for t in targets if t in sources and t != name)

    def reaches(start: str, goal: str) -> bool:
        todo, seen = [start], set()
        while todo:
            item = todo.pop()
            if item == goal:
                return True
            if item not in seen:
                seen.add(item)
                todo.extend(graph[item] - seen)
        return False

    return {f"{a} -> {b}" for a, dependencies in graph.items() for b in dependencies if reaches(b, a)}
