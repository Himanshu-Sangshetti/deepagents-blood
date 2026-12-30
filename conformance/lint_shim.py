#!/usr/bin/env python3
"""Reject imports in conformance/shim that have no use in a layer that only declares and marshals."""

import ast
import sys
from pathlib import Path

SHIM = Path(__file__).resolve().parent / "shim/deepagents"
# Modules that do the work the port is supposed to do.
FORBIDDEN = {"re", "fnmatch", "glob", "wcmatch", "bracex", "difflib", "mimetypes", "shutil", "sqlite3", "textwrap", "yaml", "langgraph.prebuilt"}
ONLY_IN_BLOOD_CLIENT = {"subprocess"}
# Tests hide ripgrep by patching `shutil.which`, so this file asks it where ripgrep is.
ALLOWED = {"backends/filesystem.py": {"shutil"}}


def imports(tree: ast.AST) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.lineno, node.module))
    return found


def main() -> int:
    problems = []
    for path in sorted(SHIM.rglob("*.py")):
        banned = FORBIDDEN if path.name == "_blood.py" else FORBIDDEN | ONLY_IN_BLOOD_CLIENT
        banned = banned - ALLOWED.get(path.relative_to(SHIM).as_posix(), set())
        for line, name in imports(ast.parse(path.read_text())):
            if any(name == module or name.startswith(f"{module}.") for module in banned):
                problems.append(f"{path.relative_to(SHIM.parents[2])}:{line}: `{name}` does work that belongs in Blood")
    print("\n".join(problems) or "shim-lint: ok")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
