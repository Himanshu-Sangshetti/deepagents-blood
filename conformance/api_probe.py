#!/usr/bin/env python3
"""What one side of the API comparison offers, printed as JSON. Run by check_api.py with its side's path."""

from __future__ import annotations

import importlib
import inspect
import json
import pkgutil
import sys
import warnings
from types import ModuleType
from typing import Any

warnings.simplefilter("ignore")
sys.path.insert(0, sys.argv[1])
import deepagents


def shape(func: Any) -> str:
    """Its parameters' names, kinds and defaults, without the annotations, which differ in spelling alone."""
    try:
        sig = inspect.signature(func)
    except (ValueError, TypeError):
        return "(?)"
    out = []
    star = False
    for p in sig.parameters.values():
        if p.kind is inspect.Parameter.KEYWORD_ONLY and not star:
            out.append("*")
            star = True
        if p.kind is inspect.Parameter.VAR_POSITIONAL:
            star = True
        if p.kind is inspect.Parameter.VAR_POSITIONAL:
            out.append(f"*{p.name}")
        elif p.kind is inspect.Parameter.VAR_KEYWORD:
            out.append(f"**{p.name}")
        else:
            default = "" if p.default is inspect.Parameter.empty else "=..."
            out.append(f"{p.name}{default}")
    return "(" + ", ".join(out) + ")"


def kind_and_signature(obj: Any) -> tuple[str, str | None]:
    if inspect.isclass(obj):
        return "class", None
    if callable(obj) and not isinstance(obj, type):
        if inspect.ismodule(obj):
            return "attribute", None
        return "callable", shape(obj)
    return "attribute", None


def members_of(cls: type) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in sorted(dir(cls)):
        if name.startswith("_") and name != "__init__":
            continue
        value = getattr(cls, name, None)
        if value is None:
            continue
        if callable(value):
            out[name] = shape(value)
        else:
            out[name] = "attribute"
    return out


def is_stub(obj: Any) -> bool:
    """The shim's stand-in for a name that is not ported: a class of its own that raises NotPortedError when used."""
    module = getattr(obj, "__module__", "") or ""
    return "stub" in module.lower() or type(obj).__name__ == "_Missing"


def describe(module: ModuleType, name: str) -> dict[str, Any] | None:
    try:
        obj = getattr(module, name)
    except Exception:  # noqa: BLE001  # Naming a stub is allowed; using it is not.
        return None
    if is_stub(obj):
        return None
    kind, signature = kind_and_signature(obj)
    spec: dict[str, Any] = {"kind": kind}
    if signature is not None:
        spec["signature"] = signature
    if kind == "class":
        spec["members"] = members_of(obj)
    return spec


def public_names(module: ModuleType) -> list[str]:
    """What the module offers: its `__all__`, or the names it defines itself that do not start with `_`."""
    exported = getattr(module, "__all__", None)
    if exported is not None:
        return sorted(exported)
    out = []
    for name in dir(module):
        if name.startswith("_") or name in ("TYPE_CHECKING", "annotations"):
            continue
        obj = getattr(module, name, None)
        if obj is None or inspect.ismodule(obj):
            continue
        if inspect.isclass(obj) or inspect.isfunction(obj) or inspect.isbuiltin(obj):
            if getattr(obj, "__module__", None) == module.__name__:
                out.append(name)
        elif isinstance(obj, (str, int, float, bool, tuple, frozenset)) and not callable(obj):
            out.append(name)
    return sorted(out)


wanted: dict[str, list[str]] = {}
if len(sys.argv) > 2:
    wanted = json.loads(open(sys.argv[2]).read())

modules: dict[str, Any] = {}
names = sorted({m.name for m in pkgutil.walk_packages(deepagents.__path__, prefix="deepagents.")} | set(wanted))
for full in ["deepagents", *sorted(names)]:
    try:
        module = importlib.import_module(full)
    except Exception:  # noqa: BLE001  # A module that cannot be imported has nothing to compare.
        continue
    entry: dict[str, Any] = {"names": {}, "all": sorted(getattr(module, "__all__", []))}
    for name in sorted(set(public_names(module)) | set(wanted.get(full, []))):
        if name in ("TYPE_CHECKING", "annotations"):
            continue
        spec = describe(module, name)
        if spec is not None:
            entry["names"][name] = spec
    modules[full] = entry
unknown = {}
try:
    getattr(deepagents, "no_such_name_anywhere")
    unknown["attribute"] = False
except AttributeError:
    unknown["attribute"] = True
try:
    importlib.import_module("deepagents.no_such_module_anywhere")
    unknown["module"] = False
except ImportError:
    unknown["module"] = True
print(json.dumps({"modules": modules, "unknown": unknown}))
