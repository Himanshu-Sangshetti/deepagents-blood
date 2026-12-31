#!/usr/bin/env python3
"""Gate against upstream logic that was dropped without anyone saying so.

    parity.py               check the ledger (conformance/parity.json); exit 1 on any problem
    parity.py inventory     print every upstream module, symbol, default and message literal
    parity.py absent        print the literals Blood does not have, for every module that has any Blood
    parity.py sync          add missing symbols to the ledger as TODO entries, which fail the check

Needs the upstream checkout that conformance/setup.sh fetches.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
UPSTREAM = REPO / ".upstream/repo/libs/deepagents/deepagents"
SHIM = REPO / "conformance/shim/deepagents"
SRC = REPO / "src"
LEDGER = REPO / "conformance/parity.json"
TYPE_EXPRESSION = re.compile(r"(?:[\w.]+(?:\[[\w.\[\], |]*\])? \| )*[\w.]+\[[\w.\[\], |]*\](?: \| [\w.\[\], ]+)*")
STATUSES = ("ported", "partial", "to do", "n/a")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
HOLE = re.compile(r"\{[^{}\n]*\}|%(?:\([a-z_]+\))?[-#0-9.]*[sdrfi]")


def definitions(tree: ast.Module) -> dict[str, list[ast.AST]]:
    """Classes, functions, methods and nested functions by qualified name, and module constants."""
    found: dict[str, list[ast.AST]] = {}

    def visit(node: ast.AST, prefix: str, top: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, *FUNCTIONS)):
                name = prefix + child.name
                found.setdefault(name, []).append(child)
                visit(child, name + ".", False)
                continue
            if top and isinstance(child, (ast.Assign, ast.AnnAssign)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for target in targets:
                    if isinstance(target, ast.Name) and target.id != "__all__":
                        found.setdefault(target.id, []).append(child)
            visit(child, prefix, top)

    visit(tree, "", True)
    return found


def signature(node: ast.AST) -> str:
    """Parameter names, kinds and defaults. Annotations are left out."""
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    out = []
    for index, (arg, default) in enumerate(zip(positional, defaults)):
        out.append(arg.arg if default is None else f"{arg.arg}={ast.unparse(default)}")
        if args.posonlyargs and index == len(args.posonlyargs) - 1:
            out.append("/")
    if args.vararg:
        out.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        out.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        out.append(arg.arg if default is None else f"{arg.arg}={ast.unparse(default)}")
    if args.kwarg:
        out.append("**" + args.kwarg.arg)
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    return prefix + ", ".join(out)


def defaults_of(nodes: list[ast.AST]) -> str:
    seen = []
    for node in nodes:
        if isinstance(node, FUNCTIONS):
            seen += [part for part in signature(node).removeprefix("async ").split(", ") if "=" in part]
    return ", ".join(dict.fromkeys(seen))


def literals(tree: ast.Module) -> list[tuple[str, list[str], int]]:
    """Message-like strings: the text, the fragments Blood must hold, and the line.

    Docstrings and log records are left out. A string is message-like when it has a space and 12
    characters or more, which takes in error texts, prompts and tool descriptions.
    """
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skip.add(id(node.value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if isinstance(owner, ast.Name) and owner.id in ("logger", "logging"):
                skip.update(id(inner) for inner in ast.walk(node))
    found: dict[str, tuple[str, list[str], int]] = {}

    def add(text: str, parts: list[str], line: int) -> None:
        stripped = text.strip()
        if len(stripped) < 12 or not re.search(r"\s", stripped) or TYPE_EXPRESSION.fullmatch(stripped):
            return
        parts = [part for part in parts if len(part.strip()) >= 6]
        if parts:
            found.setdefault(text, (text, parts, line))

    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                skip.add(id(value))
                if isinstance(value, ast.Constant):
                    parts.append(value.value)
                else:
                    parts.append("\0")
            add("".join(parts).replace("\0", "{}"), "".join(parts).split("\0"), node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            add(node.value, HOLE.split(node.value), node.lineno)
    return sorted(found.values(), key=lambda item: item[2])


ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'", "$": "$"}
TOKEN = re.compile(
    r'''(?P<comment>//[^\n]*)
      | """[ \t]*\n(?P<block>.*?)\n(?P<indent>[ \t]*)"""
      | r(?P<hashes>\#*)"(?P<raw>.*?)"(?P=hashes)
      | "(?P<text>(?:\$\{(?:[^{}"]|"(?:\\.|[^"\\])*"|\{[^{}]*\})*\}|\\.|[^"\\])*)"
      | (?P<char>'(?:\\u\{[0-9a-fA-F]+\}|\\.|[^'\\\n])')
      | (?P<plus>\+)
      | (?P<brace>[{}])
      | (?P<word>[A-Za-z_]\w*)
      | (?P<space>\s+)
      | (?P<other>.)''',
    re.S | re.X,
)
PIECE = re.compile(
    r"""\\u\{(?P<code>[0-9a-fA-F]+)\} | \\x(?P<byte>[0-9a-fA-F]{2}) | \\(?P<escape>.) | (?P<dollar>\$\$)
      | (?P<hole>\$\{(?:[^{}"]|"(?:\\.|[^"\\])*"|\{[^{}]*\})*\} | \$[A-Za-z_]\w*)""",
    re.S | re.X,
)


def decode(text: str) -> str:
    """A Blood string literal's value, with a NUL where something is interpolated."""

    def piece(match: re.Match) -> str:
        if match["code"] or match["byte"]:
            return chr(int(match["code"] or match["byte"], 16))
        if match["escape"]:
            return "" if match["escape"] == "\n" else ESCAPES.get(match["escape"], match["escape"])
        return "$" if match["dollar"] else "\0"

    return PIECE.sub(piece, text)


def dedent(match: re.Match) -> str:
    """A triple-quoted block: each line loses the closing delimiter's indentation."""
    indent = match["indent"]
    return decode("\n".join(line.removeprefix(indent) for line in match["block"].split("\n")))


def blood_strings(source: str) -> list[str]:
    """Every literal outside `test` blocks; literals joined by `+` count as one."""
    out: list[str] = []
    depth, test_depth, pending_test, joined = 0, None, False, False
    for match in TOKEN.finditer(source):
        kind = match.lastgroup
        if kind in ("space", "comment"):
            continue
        if kind == "word" and match["word"] == "test" and depth == 0:
            pending_test = True
        elif kind == "brace":
            if match["brace"] == "{":
                depth += 1
                if pending_test and test_depth is None:
                    test_depth, pending_test = depth, False
            else:
                if test_depth == depth:
                    test_depth = None
                depth -= 1
        elif kind in ("raw", "text", "indent") and test_depth is None and not pending_test:
            value = match["raw"] if kind == "raw" else dedent(match) if kind == "indent" else decode(match["text"])
            if joined and out:
                out[-1] += value
            else:
                out.append(value)
        if kind == "plus":
            joined = bool(out)
        else:
            joined = False
    return out


def corpus() -> str:
    strings = []
    for path in sorted(SRC.rglob("*.blood")):
        if not path.name.endswith("_tests.blood"):
            strings += blood_strings(path.read_text())
    return "\0".join(strings)


DECLARATION = re.compile(
    r"^\s*(?:(?:pub(?:\([a-z]+\))?|priv|shareable|linear)\s+)*(?:fn|struct|enum|service|layer|type|const|static|trait)\s+"
    r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)",
    re.M,
)


def counterpart_problem(target: str, cache: dict[str, set[str] | None]) -> str | None:
    """Why `file.blood:name` does not name a declaration, or None."""
    path, _, name = target.partition(":")
    if path not in cache:
        file = REPO / path
        cache[path] = set(DECLARATION.findall(file.read_text())) if file.is_file() else None
    declared = cache[path]
    if declared is None:
        return f"no file {path}"
    if name in declared:
        return None
    owner, _, method = name.rpartition(".")
    if owner and owner in declared and method in declared:
        return None
    return f"{path} declares no {name!r}"


def shim_signatures(module: str, upstream: dict[str, list[ast.AST]]) -> dict[str, str]:
    """Where a shim function takes other parameters than upstream's of the same name."""
    path = SHIM / module
    if not path.is_file():
        return {}
    ours = definitions(ast.parse(path.read_text()))
    out = {}
    for name, nodes in upstream.items():
        theirs = [signature(n) for n in nodes if isinstance(n, FUNCTIONS)]
        here = [signature(n) for n in ours.get(name, []) if isinstance(n, FUNCTIONS)]
        if theirs and here and here[-1] != theirs[-1]:
            out[name] = f"upstream ({theirs[-1]}) shim ({here[-1]})"
    return out


def modules() -> dict[str, ast.Module]:
    if not UPSTREAM.is_dir():
        sys.exit("parity: no upstream checkout; run conformance/setup.sh")
    return {path.relative_to(UPSTREAM).as_posix(): ast.parse(path.read_text()) for path in sorted(UPSTREAM.rglob("*.py"))}


def check(ledger: dict) -> list[str]:
    problems: list[str] = []
    cache: dict[str, set[str] | None] = {}
    text = corpus()
    upstream = modules()
    problems += [f"{m}: in the ledger but not upstream" for m in ledger if m not in upstream]
    for module, tree in upstream.items():
        entry = ledger.get(module)
        if entry is None:
            problems.append(f"{module}: missing from the ledger")
            continue
        status = entry.get("status")
        if status not in STATUSES:
            problems.append(f"{module}: status must be one of {STATUSES}")
        if status != "ported" and not entry.get("reason"):
            problems.append(f"{module}: {status!r} needs a reason")
        found = definitions(tree)
        symbols = entry.get("symbols", {})
        problems += [f"{module}: {name} is missing from the ledger" for name in found if name not in symbols]
        problems += [f"{module}: {name} is in the ledger but not upstream" for name in symbols if name not in found]
        for name, value in symbols.items():
            kind, _, reason = value.partition(":")
            if kind in ("not ported", "n/a"):
                if not reason.strip():
                    problems.append(f"{module}: {name} needs a reason")
                continue
            for target in value.split(", "):
                if ".blood:" not in target:
                    problems.append(f"{module}: {name}: {target!r} is not file.blood:name, 'not ported: why' or 'n/a: why'")
                elif why := counterpart_problem(target, cache):
                    problems.append(f"{module}: {name}: {why}")
        defaults = {name: text_ for name, nodes in found.items() if (text_ := defaults_of(nodes))}
        if defaults != entry.get("defaults", {}):
            changed = sorted(k for k in defaults.keys() | entry.get("defaults", {}).keys() if defaults.get(k) != entry.get("defaults", {}).get(k))
            problems.append(f"{module}: parameter defaults differ from the ledger: {', '.join(changed)}")
        allowed = entry.get("signatures", {})
        differs = shim_signatures(module, found)
        problems += [f"{module}: shim signature of {n}: {why}" for n, why in differs.items() if allowed.get(n, {}).get("is") != why]
        problems += [f"{module}: {n}: stale signature exception" for n in allowed if n not in differs]
        excused = entry.get("absent", {})
        absent = {s for s, parts, _ in literals(tree) if any(part not in text for part in parts)}
        if status == "ported":
            lines = {s: line for s, _, line in literals(tree)}
            problems += [f"{module}:{lines[s]}: no Blood literal holds {s[:90]!r}" for s in sorted(absent - excused.keys(), key=lines.get)]
        problems += [f"{module}: stale absent-literal exception {s[:90]!r}" for s in excused if s not in absent]
    return problems


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "check"
    ledger = json.loads(LEDGER.read_text())["modules"] if LEDGER.is_file() else {}
    if command == "inventory":
        for module, tree in modules().items():
            print(module)
            for name, nodes in definitions(tree).items():
                kind = "class" if isinstance(nodes[0], ast.ClassDef) else "def" if isinstance(nodes[0], FUNCTIONS) else "const"
                print(f"  {kind} {name} {defaults_of(nodes)}".rstrip())
            for text, _, line in literals(tree):
                print(f"  str :{line} {text[:100]!r}")
    elif command == "absent":
        text = corpus()
        for module, tree in modules().items():
            if ledger.get(module, {}).get("status") in ("ported", "partial"):
                for literal, parts, line in literals(tree):
                    if any(part not in text for part in parts):
                        print(f"{module}:{line} {literal[:110]!r}")
    elif command == "sync":
        for module, tree in modules().items():
            found = definitions(tree)
            entry = ledger.setdefault(module, {"status": "to do", "reason": "TODO"})
            symbols = entry.get("symbols", {})
            entry["symbols"] = {name: symbols.get(name, "TODO") for name in found}
            entry["defaults"] = {name: d for name, nodes in found.items() if (d := defaults_of(nodes))}
        LEDGER.write_text(json.dumps({"modules": ledger}, indent=1, ensure_ascii=False) + "\n")
    elif command == "check":
        problems = check(ledger)
        print("\n".join(problems) or f"parity: ok ({len(ledger)} modules, {sum(len(e['symbols']) for e in ledger.values())} symbols)")
        return int(bool(problems))
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
