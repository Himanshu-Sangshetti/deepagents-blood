#!/usr/bin/env python3
"""Upstream's tests for every package under libs/, against Blood: one runner, found by discovery.

A package is any folder under libs/ with a conformance/package.json. Nothing else lists packages.

    packages.py list                       the packages, one per line
    packages.py setup [PKG...]             its upstream suite, apart from the package, and its locked test deps
    packages.py build [PKG...]             blood build of its RPC binary, into build/packages/
    packages.py run PKG                    the gate: fail if a test the scoreboard has as pass no longer passes
    packages.py run PKG --record           same, then write new passes (never lowers one)
    packages.py run PKG FILE...            some test files or ids, relative to the package's tests/; with tracebacks
    packages.py inventory PKG              rebuild the list of tests from upstream itself (after moving the pin)
    packages.py summary [PKG...]           passes per test file, and the total
    packages.py stubs PKG [--check]        write the RPC stub of every upstream module that has none, and the table
    packages.py lint                       shim imports, stub tables and scoreboards of every package

PKG is the folder under libs/, such as code, acp or partners/daytona. See libs/README.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import keyword
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
LIBS = REPO / "libs"
UPSTREAM = REPO / ".upstream/repo"
SUITES = REPO / ".upstream/suite"
VENVS = REPO / ".upstream/venvs"
BINARIES = REPO / "build/packages"
OUT = HERE / "out/packages"
PIN = json.loads((HERE / "upstream.json").read_text())
SDK = "libs/deepagents"

#: What a module's RPC function may touch. The table needs all of it so a lane never has to edit the table.
NEEDS = ("std.sys.Clock", "std.sys.Env", "std.sys.Fs", "std.sys.Net", "std.sys.Process",
         "std.sys.Random", "std.Log", "std.tasks.Tasks")
GENERATED = "// Written by conformance/packages.py stubs from upstream's module list. Do not edit."
#: Imports that do the work a shim must leave to Blood. A package's package.json can add to it.
from lint_shim import FORBIDDEN, imports  # noqa: E402

Board = dict[str, str]


@dataclass(frozen=True)
class Package:
    key: str  # its folder under libs/ and upstream's libs/
    folder: Path
    config: dict

    @property
    def slug(self) -> str:
        return self.key.replace("/", "-")

    @property
    def upstream(self) -> Path:
        return UPSTREAM / "libs" / self.key

    @property
    def suite(self) -> Path:
        return SUITES / "libs" / self.key

    @property
    def venv(self) -> Path:
        return VENVS / self.slug

    @property
    def conformance(self) -> Path:
        return self.folder / "conformance"

    @property
    def shim(self) -> Path:
        return self.conformance / "shim"

    @property
    def scoreboard(self) -> Path:
        return self.conformance / "scoreboard"

    @property
    def hollow(self) -> Path:
        return self.conformance / "hollow"

    @property
    def name(self) -> str:
        """The Blood package, named after the distribution: deepagents-acp is deepagents_acp."""
        return self.config["blood"]

    @property
    def rpc_entry(self) -> str:
        return f"{self.name}_rpc.main"

    @property
    def binary(self) -> Path:
        return BINARIES / self.name

    @property
    def imports(self) -> list[str]:
        """The Python packages it replaces, which its shim declares."""
        return self.config["imports"]

    @property
    def python(self) -> str:
        return self.config["python"]


def discover() -> list[Package]:
    found = []
    for config in sorted(LIBS.glob("**/conformance/package.json")):
        folder = config.parent.parent
        found.append(Package(folder.relative_to(LIBS).as_posix(), folder, json.loads(config.read_text())))
    return found


def package(key: str) -> Package:
    for found in discover():
        if found.key == key.strip("/").removeprefix("libs/"):
            return found
    sys.exit(f"packages: no package {key}; have {', '.join(p.key for p in discover())}")


def local_sources(upstream: Path) -> list[Path]:
    """The upstream folders its pyproject takes from this repository instead of PyPI, transitively."""
    seen: list[Path] = []

    def visit(folder: Path) -> None:
        sources = tomllib.loads((folder / "pyproject.toml").read_text()).get("tool", {}).get("uv", {}).get("sources", {})
        for source in sources.values():
            for entry in source if isinstance(source, list) else [source]:
                if isinstance(entry, dict) and "path" in entry:
                    path = (folder / entry["path"]).resolve()
                    if path not in seen:
                        seen.append(path)
                        visit(path)

    visit(upstream.resolve())
    return seen


def shims(pkg: Package) -> list[Path]:
    """Its own shim, then those of the local packages it depends on; the SDK's comes from conformance/shim."""
    by_upstream = {p.upstream.resolve(): p for p in discover()}
    paths = [pkg.shim]
    for source in local_sources(pkg.upstream):
        if source == (UPSTREAM / SDK).resolve():
            continue
        if source not in by_upstream:
            sys.exit(f"packages: {pkg.key} depends on {source.relative_to(UPSTREAM)}, which has no libs/ package here")
        paths.append(by_upstream[source].shim)
    return [*paths, HERE / "shim", HERE / "libshim", HERE]


def binaries_env(pkg: Package) -> dict[str, str]:
    """Where each shim's client finds its binary."""
    by_upstream = {p.upstream.resolve(): p for p in discover()}
    env = {}
    for each in [pkg, *(by_upstream[s] for s in local_sources(pkg.upstream) if s in by_upstream)]:
        for name in each.imports:
            env[f"BLOOD_BINARY_{name.upper()}"] = str(each.binary)
    return env


# ---- setup


def fingerprint(pkg: Package) -> str:
    return hashlib.sha256(json.dumps([PIN["commit"], pkg.config], sort_keys=True).encode()).hexdigest()


def setup(pkg: Package) -> None:
    """The suite without the package itself, so only the shim can answer `import`, and a venv of upstream's locked deps."""
    if not (REPO / ".upstream/ready").exists():
        sys.exit("packages: run conformance/setup.sh first")
    ready = VENVS / f"{pkg.slug}.ready"
    if ready.exists() and ready.read_text() == fingerprint(pkg):
        return
    shutil.rmtree(pkg.suite, ignore_errors=True)
    leave_out = {*pkg.imports, ".venv", "__pycache__"}
    shutil.copytree(pkg.upstream, pkg.suite, ignore=lambda folder, names: [n for n in names if Path(folder) == pkg.upstream and n in leave_out])
    shutil.rmtree(pkg.venv, ignore_errors=True)
    VENVS.mkdir(parents=True, exist_ok=True)
    requirements = VENVS / f"{pkg.slug}.txt"
    export = ["uv", "export", "-q", "--frozen", *pkg.config.get("export", ["--group", "test"]),
              "--no-emit-project", "--no-emit-local", "--no-hashes", "-o", str(requirements)]
    subprocess.run(export, cwd=pkg.upstream, check=True)
    subprocess.run(["uv", "venv", "-q", "--python", pkg.python, str(pkg.venv)], check=True)
    subprocess.run(["uv", "pip", "install", "-q", "--no-deps", "--python", str(pkg.venv / "bin/python"), "-r", str(requirements)], check=True)
    ready.write_text(fingerprint(pkg))


def build(pkg: Package) -> None:
    BINARIES.mkdir(parents=True, exist_ok=True)
    subprocess.run(["blood", "build", pkg.rpc_entry, "-o", str(pkg.binary)], cwd=pkg.conformance / "rpc", check=True)


# ---- running


def has_module(pkg: Package, name: str) -> bool:
    found = subprocess.run([str(pkg.venv / "bin/python"), "-c", f"import importlib.util as u; exit(u.find_spec('{name}') is None)"])
    return found.returncode == 0


def run_pytest(pkg: Package, targets: list[str], *, upstream: bool = False, verbose: bool = False) -> Board:
    """Statuses by test id, relative to the package's tests/, from upstream's own code or from the shims."""
    out = OUT / pkg.slug / ("upstream" if upstream else "blood")
    out.mkdir(parents=True, exist_ok=True)
    results = out / "results.json"
    results.unlink(missing_ok=True)
    path = [pkg.upstream, *local_sources(pkg.upstream), HERE] if upstream else shims(pkg)
    env = {
        **os.environ,
        **binaries_env(pkg),
        "PYTHONPATH": os.pathsep.join(map(str, path)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "CONFORMANCE_RESULTS": str(results),
        "CONFORMANCE_PREFIX": "tests/",
        "OPENAI_API_KEY": "fake",
        "ANTHROPIC_API_KEY": "fake",
        **pkg.config.get("env", {}),
    }
    if not upstream:
        # A pass counts only if this package's own Blood answered during the test.
        env["CONFORMANCE_CLIENT"] = ",".join(f"{name}._blood" for name in pkg.imports)
    parallel = not verbose and has_module(pkg, "xdist")
    command = [
        str(pkg.venv / "bin/python"), "-m", "pytest", "-p", "plugin", "-p", "no:cacheprovider",
        "-q", "--continue-on-collection-errors", *pkg.config.get("pytest_args", []),
        *(["--tb=short"] if verbose else ["--tb=no"]),
        *(["-n", os.environ.get("CONFORMANCE_JOBS", "auto")] if parallel else []),
        *([f"tests/{target}" for target in targets] or pkg.config["tests"]),
    ]
    with (out / "pytest.log").open("w") as log:
        subprocess.run(command, cwd=pkg.suite, env=env, stdout=None if verbose else log, stderr=subprocess.STDOUT, check=False, timeout=3600)
    if not results.exists():
        sys.exit(f"packages: pytest did not finish for {pkg.key}; see {out / 'pytest.log'}")
    statuses = json.loads(results.read_text())
    if not upstream:
        for test in flat_dir(pkg.hollow):
            if statuses.get(test) == "pass":
                statuses[test] = "vacuous"
    return statuses


def board_file(folder: Path, test_file: str) -> Path:
    return folder / f"{test_file.removesuffix('.py')}.json"


def flat_dir(folder: Path) -> dict[str, str]:
    """`{file::name: value}` from one JSON object per upstream test file, which keeps lanes out of each other's files."""
    found = {}
    for path in sorted(folder.rglob("*.json")):
        file = path.relative_to(folder).with_suffix(".py").as_posix()
        found.update({f"{file}::{name}": value for name, value in json.loads(path.read_text()).items()})
    return found


def save(pkg: Package, board: Board, *, prune: bool = False) -> None:
    nested: dict[str, dict[str, str]] = {}
    for test in sorted(board):
        file, name = test.split("::", 1)
        nested.setdefault(file, {})[name] = board[test]
    if prune:
        shutil.rmtree(pkg.scoreboard, ignore_errors=True)
    for file, tests in nested.items():
        target = board_file(pkg.scoreboard, file)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(tests, indent=1, ensure_ascii=False) + "\n"
        if not target.exists() or target.read_text() != text:
            target.write_text(text)


def passed(board: Board) -> int:
    return sum(status == "pass" for status in board.values())


def run(pkg: Package, targets: list[str], record: bool) -> int:
    board = flat_dir(pkg.scoreboard)
    if not board:
        print(f"{pkg.key}: no scoreboard yet; run packages.py inventory {pkg.key}")
        return 0
    if targets or record:
        results = run_pytest(pkg, targets, verbose=bool(targets))
    else:
        # The gate only has to keep passes: it runs the test files that have one, so an unported package costs nothing.
        kept = sorted({test.split("::", 1)[0] for test, status in board.items() if status == "pass"})
        results = run_pytest(pkg, kept) if kept else {}
        board_now = {test: status for test, status in board.items() if test.split("::", 1)[0] in kept}
        board, unrun = board_now, {test: status for test, status in board.items() if test not in board_now}
    # A test the shim makes skip proves nothing: it is a fail.
    now = {test: results.get(test, "fail") if results.get(test) in ("pass", "vacuous") else "fail" for test in board if not targets or test in results}
    regressed = [test for test, status in now.items() if board[test] == "pass" and status != "pass"]
    flaky = []
    if regressed and not targets:
        retry = run_pytest(pkg, [test for test in regressed])
        now.update({test: retry.get(test, "fail") for test in regressed})
        flaky = [test for test in regressed if now[test] == "pass"]
        regressed = [test for test in regressed if now[test] != "pass"]
    gained = [test for test, status in now.items() if status == "pass" and board[test] != "pass"]
    total = len(board) + (len(unrun) if not (targets or record) else 0)
    before = passed(board)
    if record:
        board.update({test: status for test, status in now.items() if board[test] != "pass"})
        save(pkg, board)
    print(f"Scoreboard: {before} -> {before + len(gained) - len(regressed)} of {total} ({pkg.key})")
    for test in flaky:
        print(f"FLAKY {test}")
    for test in regressed:
        print(f"REGRESSED {test}")
    if gained and not record and not targets:
        print(f"{len(gained)} new passes are not recorded; run conformance/packages.py run {pkg.key} --record")
    if not (targets or record) and unrun:
        print(f"{len(unrun)} tests in files without a pass were not run; --record runs them all")
    return int(bool(regressed))


def inventory(pkg: Package) -> int:
    """Every test upstream passes here, from upstream itself. Ones it fails are kept out and listed, with a reason."""
    old = flat_dir(pkg.scoreboard)
    upstream = run_pytest(pkg, [], upstream=True)
    broken = sorted(test for test, status in upstream.items() if status == "fail")
    lost = sorted(test for test, status in old.items() if status == "pass" and upstream.get(test) != "pass")
    if lost:
        # Upstream failing or dropping a test Blood passes is a broken environment or a moved pin; neither is decided here.
        sys.exit(f"packages: upstream does not pass {len(lost)} tests the scoreboard has as pass, so nothing was written: {lost[:5]}")
    save(pkg, {test: old.get(test, "fail") for test, status in upstream.items() if status == "pass"}, prune=True)
    excluded = pkg.conformance / "upstream_fails.json"
    if broken:
        excluded.write_text(json.dumps(dict.fromkeys(broken, "fails under upstream's own code here"), indent=1) + "\n")
        print(f"{pkg.key}: {len(broken)} tests fail under upstream itself and are left out; see {excluded.relative_to(REPO)}")
    else:
        excluded.unlink(missing_ok=True)
    summary(pkg)
    return 0


def summary(pkg: Package) -> None:
    board = flat_dir(pkg.scoreboard)
    files: dict[str, Board] = {}
    for test, status in board.items():
        files.setdefault(test.split("::", 1)[0], {})[test] = status
    for file, tests in sorted(files.items()):
        print(f"{passed(tests):5} of {len(tests):4}  {pkg.key}/{file}")
    print(f"{passed(board):5} of {len(board):4}  {pkg.key} total")


# ---- RPC stubs: one file per upstream module, so lanes never share a dispatch line


@dataclass(frozen=True)
class Module:
    python: str  # deepagents_code.tui.widgets.diff
    namespace: str  # deepagents_code.tui.widgets
    function: str  # diff_rpc
    file: Path  # libs/code/src/tui/widgets/diff_rpc.blood


IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def modules(pkg: Package) -> list[Module]:
    """Every upstream module of the package, mapped to its RPC file. One import package is src/ itself, as the SDK's."""
    found = []
    for name in pkg.imports:
        root = pkg.upstream / name
        base = pkg.folder / "src" if len(pkg.imports) == 1 else pkg.folder / "src" / name
        for path in sorted(root.rglob("*.py")):
            parts = path.relative_to(root).with_suffix("").parts
            if not all(IDENTIFIER.match(part) for part in parts[:-1]) or not (path.parent / "__init__.py").exists():
                continue
            if parts[-1] == "__main__" or not IDENTIFIER.match(parts[-1]):
                continue
            folder = parts[:-1]
            leaf = "init" if parts[-1] == "__init__" else parts[-1]
            if any(keyword.iskeyword(part) for part in parts):
                continue
            python = ".".join([name, *folder] + ([] if parts[-1] == "__init__" else [parts[-1]]))
            found.append(Module(python, ".".join([name, *folder]), f"{leaf}_rpc", base.joinpath(*folder, f"{leaf}_rpc.blood")))
    return found


def layer_name(pkg: Package) -> str:
    return "".join(part.title() for part in pkg.name.split("_"))


def table(pkg: Package) -> str:
    rows = []
    for module in modules(pkg):
        relative = module.namespace.removeprefix(pkg.name).lstrip(".") if len(pkg.imports) == 1 else module.namespace
        call = ".".join(filter(None, [relative, module.function]))
        rows.append(f'        "{module.python}" => {call}(name, p)?,')
    needs = ", ".join(NEEDS)
    return "\n".join([
        GENERATED,
        f"/// Each upstream module of {pkg.key} to its `*_rpc` function. A module answers in its own file.",
        f"namespace {pkg.name}",
        "",
        f"pub fn rpc_table(module: str, name: str, p: deepagents.py.Params) -> std.json.Value needs {{ {needs} }} fails {{ deepagents.py.Raise }} {{",
        "    match module {",
        *rows,
        '        _ => fail deepagents.py.Raise.not_ported("$module:$name"),',
        "    }",
        "}",
        "",
        f"/// What `{pkg.name}_rpc` serves.",
        f"pub layer bridge.Dispatch.{layer_name(pkg)}: bridge.Dispatch needs {{ {needs} }} {{",
        "    fn call(module: str, name: str, p: deepagents.py.Params) -> std.json.Value fails { deepagents.py.Raise } {",
        "        rpc_table(module, name, p)?",
        "    }",
        "}",
        "",
    ])


def stub(module: Module) -> str:
    return "\n".join([
        f"/// `{module.python}` over RPC.",
        f"namespace {module.namespace}",
        "",
        f"pub fn {module.function}(name: str, p: deepagents.py.Params) -> std.json.Value fails {{ deepagents.py.Raise }} {{",
        "    match name {",
        f'        _ => fail deepagents.py.Raise.not_ported("{module.python}:$name"),',
        "    }",
        "}",
        "",
    ])


def stubs(pkg: Package, check: bool) -> int:
    """Write what is missing; with --check, only say so. A stub that exists is the lane's, and never rewritten."""
    problems = []
    for module in modules(pkg):
        if not module.file.exists():
            problems.append(f"missing {module.file.relative_to(REPO)}")
            if not check:
                module.file.parent.mkdir(parents=True, exist_ok=True)
                module.file.write_text(stub(module))
    target = pkg.folder / "src/rpc_table.blood"
    if not target.exists() or target.read_text() != table(pkg):
        problems.append(f"out of date: {target.relative_to(REPO)}")
        if not check:
            target.write_text(table(pkg))
    if check:
        for problem in problems:
            print(f"{pkg.key}: {problem}; run conformance/packages.py stubs {pkg.key}")
        return int(bool(problems))
    print(f"{pkg.key}: {len(modules(pkg))} modules, {len(problems)} files written")
    return 0


# ---- lint


def pinned(ref: str | None) -> str:
    text = (HERE / "upstream.json").read_text() if ref is None else subprocess.run(
        ["git", "show", f"{ref}:conformance/upstream.json"], cwd=REPO, capture_output=True, text=True, check=True).stdout
    return json.loads(text)["commit"]


def lowered(base: str = "origin/main") -> list[str]:
    """Tests `base` has as pass in any libs/ scoreboard that this tree does not, wherever the package went.

    Only a moved pin may drop a test, and only one that upstream no longer has: inventory refuses the rest.
    """
    if subprocess.run(["git", "rev-parse", "-q", "--verify", f"{base}^{{commit}}"], cwd=REPO, capture_output=True).returncode:
        return []
    listing = [path for path in subprocess.run(["git", "ls-tree", "-r", "--name-only", base, "--", "libs"], cwd=REPO,
                                               capture_output=True, text=True, check=True).stdout.split()
               if re.match(r"^libs/.+/conformance/scoreboard/.+\.json$", path)]
    if not listing:
        return []
    batch = "".join(f"{base}:{path}\n" for path in listing)
    blobs = subprocess.run(["git", "cat-file", "--batch"], cwd=REPO, input=batch.encode(), capture_output=True, check=True).stdout
    moved = pinned(base) != pinned(None)
    problems = []
    for path in listing:
        header, _, blobs = blobs.partition(b"\n")
        size = int(header.split()[2])
        body, blobs = blobs[:size], blobs[size + 1 :]
        here = REPO / path
        now = json.loads(here.read_text()) if here.exists() else {}
        for name, status in json.loads(body).items():
            if status == "pass" and now.get(name, "pass" if moved else "gone") != "pass":
                problems.append(f"{path}: {name} was pass on {base}; the scoreboard only goes up")
    return problems


def lint() -> int:
    """Shims only declare and marshal; tables match upstream; scoreboards are one object of statuses per test file."""
    problems = []
    for pkg in discover():
        banned = FORBIDDEN | set(pkg.config.get("forbidden_imports", []))
        for path in sorted(pkg.shim.rglob("*.py")):
            for line, name in imports(__import__("ast").parse(path.read_text())):
                if any(name == module or name.startswith(f"{module}.") for module in banned):
                    problems.append(f"{path.relative_to(REPO)}:{line}: `{name}` does work that belongs in Blood")
                if name == "subprocess":
                    problems.append(f"{path.relative_to(REPO)}:{line}: only the SDK's client starts processes")
        for path in sorted(pkg.scoreboard.rglob("*.json")):
            tests = json.loads(path.read_text())
            if not isinstance(tests, dict) or not all(s in ("pass", "vacuous", "fail") for s in tests.values()):
                problems.append(f"{path.relative_to(REPO)}: not an object of pass, vacuous or fail")
        if UPSTREAM.exists():
            with open(os.devnull, "w") as quiet:
                sys.stdout, real = quiet, sys.stdout
                try:
                    stale = stubs(pkg, check=True)
                finally:
                    sys.stdout = real
            if stale:
                problems.append(f"{pkg.key}: RPC stubs are out of date; run conformance/packages.py stubs {pkg.key}")
    problems += lowered()
    print("\n".join(problems) or f"packages-lint: ok ({len(discover())} packages)")
    return int(bool(problems))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    for name in ("setup", "build", "summary"):
        commands.add_parser(name).add_argument("packages", nargs="*")
    runner = commands.add_parser("run")
    runner.add_argument("package")
    runner.add_argument("targets", nargs="*")
    runner.add_argument("--record", action="store_true")
    commands.add_parser("inventory").add_argument("package")
    stubber = commands.add_parser("stubs")
    stubber.add_argument("package")
    stubber.add_argument("--check", action="store_true")
    commands.add_parser("lint")
    args = parser.parse_args()

    chosen = lambda: [package(key) for key in args.packages] or discover()  # noqa: E731
    match args.command:
        case "list":
            print("\n".join(pkg.key for pkg in discover()))
        case "setup":
            for pkg in chosen():
                setup(pkg)
        case "build":
            for pkg in chosen():
                build(pkg)
        case "summary":
            for pkg in chosen():
                summary(pkg)
        case "run":
            return run(package(args.package), args.targets, args.record)
        case "inventory":
            return inventory(package(args.package))
        case "stubs":
            return stubs(package(args.package), args.check)
        case "lint":
            return lint()
    return 0


if __name__ == "__main__":
    sys.exit(main())
