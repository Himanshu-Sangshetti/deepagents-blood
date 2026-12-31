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
import operator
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


def parameters(node: ast.AST) -> list[str]:
    """Parameter names, kinds and defaults, one per item. Annotations are left out."""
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
    return out


def signature(node: ast.AST) -> str:
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    return prefix + ", ".join(parameters(node))


def defaults_of(nodes: list[ast.AST]) -> str:
    seen = []
    for node in nodes:
        if isinstance(node, FUNCTIONS):
            seen += [part for part in parameters(node) if "=" in part]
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
    inner: list[str] = []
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
            if kind == "text":
                for piece in PIECE.finditer(match["text"]):
                    if piece["hole"] and piece["hole"].startswith("${"):
                        inner += blood_strings(piece["hole"][2:-1])
            if joined and out:
                out[-1] += value
            else:
                out.append(value)
        if kind == "plus":
            joined = bool(out)
        else:
            joined = False
    return out + inner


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


def literal_values(node: ast.AST, constants: dict[str, ast.AST]) -> list[object] | None:
    """The numbers and strings written out in an upstream constant, or None when there are none to compare.

    Members of a collection that are not literals are left out.
    """
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, (int, float, str)) and not isinstance(node.value, bool) else None
    if isinstance(node, ast.Name) and node.id in constants:
        return literal_values(constants[node.id], constants)
    if isinstance(node, ast.BinOp):
        sides = [literal_values(side, constants) for side in (node.left, node.right)]
        if all(side and len(side) == 1 for side in sides):
            ops = {ast.Mult: operator.mul, ast.Add: operator.add, ast.Sub: operator.sub, ast.LShift: operator.lshift}
            if type(node.op) in ops:
                return [ops[type(node.op)](sides[0][0], sides[1][0])]
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("frozenset", "set", "tuple"):
        return literal_values(node.args[0], constants) if len(node.args) == 1 else None
    if isinstance(node, (ast.Tuple, ast.List, ast.Set, ast.Dict)):
        items = [*node.keys, *node.values] if isinstance(node, ast.Dict) else node.elts
        values = [literal_values(item, constants) for item in items if item is not None]
        return [v for value in values if value for v in value] or None
    return None


def declaration(target: str) -> tuple[str, str] | None:
    """The keyword and source text of the declaration `file.blood:name` names."""
    path, _, name = target.partition(":")
    source = (REPO / path).read_text()
    found = list(DECLARATION.finditer(source))

    def span(index: int) -> tuple[str, str]:
        match = found[index]
        end = next((m.start() for m in found[index + 1 :] if indent(m) <= indent(match)), len(source))
        return match[0].split()[-2], source[match.start() : end]

    def indent(match: re.Match) -> int:
        line = match[0].lstrip("\n")
        return len(line) - len(line.lstrip())

    for index, match in enumerate(found):
        if match[1] == name:
            return span(index)
    owner, _, method = name.rpartition(".")
    for index, match in enumerate(found):
        if match[1] == owner:
            for inner in range(index + 1, len(found)):
                if found[inner][1] == method:
                    return span(inner)
    return None


NUMBER = re.compile(r"(?<![\w.])\d[\d_]*(?:\.\d+)?(?:\s*(?:\*|\+|<<)\s*\d[\d_]*)*(?![\w.])")


def blood_numbers(source: str) -> set[float]:
    code = "".join(" " if m.lastgroup in ("comment", "raw", "text", "indent", "char") else m[0] for m in TOKEN.finditer(source))
    return {eval(m[0], {"__builtins__": {}}) for m in NUMBER.finditer(code)}  # noqa: S307  # digits and operators only


def holds(values: list[object], targets: list[str]) -> bool:
    """Whether the named declarations define `values`. A lone number needs a `const` of its own."""
    spans = [found for target in targets if (found := declaration(target))]
    strings = [text for _, source in spans for text in blood_strings(source)]
    words, text = set(strings), "\0".join(strings)
    scalar = len(values) == 1 and not isinstance(values[0], str)
    numbers = {n for kind, source in spans if kind == "const" or not scalar for n in blood_numbers(source)}

    def held(value: object) -> bool:
        if not isinstance(value, str):
            return value in numbers
        # A name must be a literal of its own; only a sentence may sit inside a longer one.
        return value in text if re.search(r"\s", value) else value in words

    return all(map(held, values))


def constant_problems(module: str, entry: dict, found: dict[str, list[ast.AST]]) -> list[str]:
    """A mapped constant's value must be in its counterpart, or `converted` must say what holds it instead."""
    constants = {name: nodes[-1].value for name, nodes in found.items() if isinstance(nodes[-1], (ast.Assign, ast.AnnAssign))}
    converted = entry.get("converted", {})
    problems, excused = [], set()
    for name, node in constants.items():
        mapped = entry.get("symbols", {}).get(name, "")
        targets = [t for t in mapped.split(", ") if ".blood:" in t and not mapped.startswith(("not ported:", "n/a:"))]
        values = literal_values(node, constants) if node is not None else None
        if not targets or not values or any(declaration(t) is None for t in targets) or holds(values, targets):
            continue
        excused.add(name)
        expected = converted.get(name, {}).get("blood")
        if expected is not None and converted[name].get("upstream") != ast.unparse(node):
            problems.append(f"{module}: {name}: upstream's value changed since it was converted")
        elif expected is None:
            problems.append(f"{module}: {name}: {mapped} does not define {ast.unparse(node)[:60]}")
        elif not any(expected in declaration(t)[1] for t in targets):
            problems.append(f"{module}: {name}: {mapped} no longer holds {expected!r}")
    return problems + [f"{module}: {name}: stale conversion" for name in converted if name not in excused]


def blood_defaults(entry: dict) -> dict[str, str]:
    """The parameter defaults of the Blood functions the ledger names."""
    out = {}
    targets = {t for value in entry.get("symbols", {}).values() if not value.startswith(("not ported:", "n/a:")) for t in value.split(", ")}
    for target in sorted(targets):
        if ".blood:" not in target or not (REPO / target.partition(":")[0]).is_file():
            continue
        found = declaration(target)
        if not found or found[0] != "fn":
            continue
        depth, part, parts = 0, "", []
        for char in found[1][found[1].find("(") :]:
            depth += char in "([{<"
            depth -= char in ")]}>"
            if depth == 1 and char == "," or depth == 0:
                parts.append(part)
                part = ""
                if depth == 0:
                    break
            else:
                part += char
        defaults = [" ".join(p.split()).removeprefix("(") for p in parts if " = " in p]
        if defaults:
            out[target] = ", ".join(defaults)
    return out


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
        problems += constant_problems(module, entry, found)
        if (ours := blood_defaults(entry)) != entry.get("blood_defaults", {}):
            changed = sorted(k for k in ours.keys() | entry.get("blood_defaults", {}).keys() if ours.get(k) != entry.get("blood_defaults", {}).get(k))
            problems.append(f"{module}: Blood parameter defaults differ from the ledger: {', '.join(changed)}")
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
            if ours := blood_defaults(entry):
                entry["blood_defaults"] = ours
            else:
                entry.pop("blood_defaults", None)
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
