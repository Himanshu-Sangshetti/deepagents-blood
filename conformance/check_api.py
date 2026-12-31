"""How the public API of `deepagents` differs from upstream's, name by name and signature by signature.

Every module, public name and signature upstream has is looked for in the shim that answers for Blood. What is missing,
or has another signature, has to be listed in `conformance/api_gaps.json`, so that a new gap fails this check. The list
is also what docs/COMPATIBILITY.md is written from.

    check_api.py            compare, and fail on a gap not listed, or a listed one that is gone
    check_api.py --write    replace the list with what is found, to review
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import pkgutil
import sys
import warnings
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).parent
REPO = HERE.parent
SIDES = {"upstream": REPO / ".upstream/repo/libs/deepagents", "blood": HERE / "shim"}
GAPS = HERE / "api_gaps.json"
PACKAGE = "deepagents"


def _in(path: Path, ask: Any) -> Any:
    """`ask()` with `path` first on the import path, in a process of its own area: the two packages share names."""
    raise NotImplementedError


def _probe(side: str, wanted: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """What this side offers, as JSON: {"modules": {name: {"names": {name: spec}}}, "all": {...}}."""
    import subprocess
    import tempfile

    code = Path(__file__).with_name("api_probe.py")
    command = [sys.executable, str(code), str(SIDES[side])]
    if wanted is not None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as file:
            json.dump(wanted, file)
        command.append(file.name)
    run = subprocess.run(command, capture_output=True, text=True)
    if run.returncode:
        raise RuntimeError(f"probing {side} failed:\n{run.stderr}")
    return json.loads(run.stdout)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    up = _probe("upstream")
    blood = _probe("blood", {name: sorted(info["names"]) for name, info in up["modules"].items()})
    gaps: list[dict[str, str]] = []
    for module, info in sorted(up["modules"].items()):
        theirs = blood["modules"].get(module)
        if theirs is None:
            gaps.append({"where": module, "what": "module", "detail": "the module is not there"})
            continue
        for name, spec in sorted(info["names"].items()):
            ours = theirs["names"].get(name)
            if ours is None:
                gaps.append({"where": f"{module}.{name}", "what": "name", "detail": "missing, or a stub that raises NotPortedError"})
            elif ours["kind"] != spec["kind"]:
                gaps.append({"where": f"{module}.{name}", "what": "kind", "detail": f"upstream is a {spec['kind']}, Blood a {ours['kind']}"})
            elif spec["kind"] == "callable" and ours["signature"] != spec["signature"]:
                gaps.append({"where": f"{module}.{name}", "what": "signature", "detail": f"upstream {spec['signature']}\n          Blood    {ours['signature']}"})
            elif spec["kind"] == "class":
                for part, spec2 in sorted(spec["members"].items()):
                    ours2 = ours["members"].get(part)
                    if ours2 is None:
                        gaps.append({"where": f"{module}.{name}.{part}", "what": "member", "detail": "missing, or a stub that raises NotPortedError"})
                    elif ours2 != spec2:
                        gaps.append({"where": f"{module}.{name}.{part}", "what": "signature" if ours2 != "attribute" else "member", "detail": f"upstream {spec2}\n          Blood    {ours2}"})
        if info["all"] != theirs["all"]:
            gaps.append({"where": f"{module}.__all__", "what": "exports", "detail": f"upstream {info['all']}\n          Blood    {theirs['all']}"})
    for what, where in (("attribute", "an unknown attribute"), ("module", "an unknown module import")):
        if up["unknown"].get(what) and not blood["unknown"].get(what):
            gaps.append({"where": f"deepagents: {where}", "what": "unknown name", "detail": f"upstream raises {'AttributeError' if what == 'attribute' else 'ImportError'}, Blood answers with a stub"})
    for module, info in sorted(up["modules"].items()):
        for name in sorted(info["names"]):
            if module in blood["modules"] and name not in blood["modules"][module]["names"] and name in info["names"]:
                pass
    gaps = _dedupe(gaps)
    if args.write:
        GAPS.write_text(json.dumps(gaps, indent=1) + "\n")
        print(f"check_api: wrote {len(gaps)} gaps to {GAPS.relative_to(REPO)}")
        return 0
    known = json.loads(GAPS.read_text()) if GAPS.exists() else []
    known_by = {(g["where"], g["what"]): g["detail"] for g in known}
    found_by = {(g["where"], g["what"]): g["detail"] for g in gaps}
    problems = [f"new: {g['where']} ({g['what']}): {g['detail']}" for g in gaps if (g["where"], g["what"]) not in known_by]
    problems += [f"gone, take it out of {GAPS.name}: {g['where']} ({g['what']})" for g in known if (g["where"], g["what"]) not in found_by]
    problems += [
        f"changed: {g['where']} ({g['what']}):\n          was {known_by[(g['where'], g['what'])]}\n          now {g['detail']}"
        for g in gaps
        if (g["where"], g["what"]) in known_by and known_by[(g["where"], g["what"])] != g["detail"]
    ]
    if problems:
        print("\n".join(problems))
        return 1
    print(f"check_api: ok, {len(gaps)} known gaps")
    return 0


def _dedupe(gaps: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    out = []
    for gap in gaps:
        key = (gap["where"], gap["what"])
        if key not in seen:
            seen.add(key)
            out.append(gap)
    return out


if __name__ == "__main__":
    sys.exit(main())
