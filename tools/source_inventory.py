"""Verify signature and documentation coverage and report exact duplicate statement blocks."""

import ast
from collections import defaultdict
from pathlib import Path


def audit(package: Path) -> tuple[set[str], dict[str, int], dict[str, list[str]]]:
    missing: set[str] = set()
    totals = dict(functions=0, typed=0, public=0, public_typed=0, public_documented=0)
    duplicates: dict[str, list[str]] = defaultdict(list)

    def visit(nodes: list[ast.stmt], module: str, classes: tuple[str, ...]) -> None:
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                visit(node.body, module, (*classes, node.name))
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            qualified = ".".join((module, *classes, node.name))
            # Overloads declare one callable's input forms. Its implementation
            # below owns the public documentation and counts once in the inventory.
            if any(isinstance(d, ast.Name) and d.id == "overload" for d in node.decorator_list):
                continue
            args = node.args
            params = [*args.posonlyargs, *args.args, *args.kwonlyargs]
            if classes and params and params[0].arg in ("self", "cls"):
                params = params[1:]
            params += [a for a in (args.vararg, args.kwarg) if a is not None]
            typed = all(p.annotation is not None for p in params) and node.returns is not None
            public = not any(name.startswith("_") for name in (*classes, node.name))
            doc = ast.get_docstring(node)
            totals["functions"] += 1
            totals["typed"] += typed
            totals["public"] += public
            totals["public_typed"] += public and typed
            totals["public_documented"] += public and bool(doc)
            for param in params:
                if param.annotation is None:
                    missing.add(qualified + ":param:" + param.arg)
            if node.returns is None:
                missing.add(qualified + ":return")
            if public and not doc:
                missing.add(qualified + ":documentation")
            body = node.body[1:] if doc else node.body
            parts = [ast.dump(stmt) for stmt in body]
            for index in range(len(parts) - 3):
                signature = "\n".join(parts[index : index + 4])
                duplicates[signature].append(f"{qualified}:{body[index].lineno}")

    for path in sorted(package.rglob("*.py")):
        module = ".".join(path.relative_to(package).with_suffix("").parts)
        visit(ast.parse(path.read_bytes()).body, module, ())
    return missing, totals, {k: v for k, v in duplicates.items() if len(set(v)) > 1}
