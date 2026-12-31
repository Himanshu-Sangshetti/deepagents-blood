"""What every package shim under `libs/` shares: its road to the package's Blood binary, and stubs.

A package shim has three kinds of file, each a mirror of an upstream module:

    deepagents_acp/__init__.py    libshim.package(__name__)   names that are not ported yet become stubs
    deepagents_acp/_blood.py      libshim.client(__name__)    the one road to Blood, used by nothing but `rpc`
    deepagents_acp/utils.py       rpc = libshim.rpc(__name__) rpc("name", **params) calls `module:name` in Blood

The client is the SDK shim's own `_blood.py`, loaded again for the package's binary, so callbacks, lanes and errors
behave the same. See conformance/README.md and libs/README.md.
"""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import importlib.util
import os
import sys
import types
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SDK_CLIENT = REPO / "conformance/shim/deepagents/_blood.py"


def binary(package: str) -> Path:
    """The package's binary: `$BLOOD_BINARY_<PACKAGE>` or the one `blood build` leaves in its folder."""
    given = os.environ.get(f"BLOOD_BINARY_{package.upper()}")
    if given:
        return Path(given)
    return _find(package)


def _find(package: str) -> Path:
    for manifest in sorted(REPO.glob("libs/**/package.blood")):
        if f'name: "{package}"' in manifest.read_text():
            return manifest.parent / package
    raise LookupError(f"no package.blood under libs/ is named {package}")


def client(name: str) -> types.ModuleType:
    """The SDK's RPC client, as module `name`, talking to the binary of the package `name` belongs to."""
    package = name.split(".", 1)[0]
    spec = importlib.util.spec_from_file_location(name, SDK_CLIENT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    module.BINARY = binary(package)
    if not module.BINARY.exists():
        raise FileNotFoundError(f"{module.BINARY} is not built; run conformance/packages.py build")
    return module


def rpc(module: str):
    """`rpc(name, **params)` calls `name` of the Python module `module` in Blood; `rpc.a(name, **params)` awaits it."""
    blood = importlib.import_module(module.split(".", 1)[0] + "._blood")

    def call(function: str, /, *, host: Any = None, **params: Any) -> Any:
        return blood.call(f"{module}:{function}", host=host, **params)

    async def acall(function: str, /, *, host: Any = None, **params: Any) -> Any:
        return await blood.acall(f"{module}:{function}", host=host, **params)

    call.a = acall
    call.blood = blood
    return call


class _Missing(type):
    """Using a missing name fails; naming it in an annotation, a base class or a tuple does not."""

    def __call__(cls, *args: object, **kwargs: object) -> object:
        raise _not_ported(cls.__module__)(f"{cls.__module__}.{cls.__qualname__} is not ported to Blood")

    def __getattr__(cls, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        return missing(cls.__module__, f"{cls.__qualname__}.{name}")

    def __iter__(cls) -> object:
        raise _not_ported(cls.__module__)(f"{cls.__module__}.{cls.__qualname__} is not ported to Blood")

    def __getitem__(cls, item: object) -> object:
        return cls


def _not_ported(module: str) -> type[BaseException]:
    return importlib.import_module(module.split(".", 1)[0] + "._blood").NotPortedError


def missing(module: str, name: str) -> type:
    return _Missing(name, (), {"__module__": module, "__qualname__": name})


def attribute(module: str):
    """A module `__getattr__` that answers with stubs, so a half-ported module can still be imported."""

    def __getattr__(name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        root = sys.modules.get(module)
        for folder in getattr(root, "__path__", ()):
            if os.path.isfile(os.path.join(folder, f"{name}.py")) or os.path.isdir(os.path.join(folder, name)):
                return importlib.import_module(f"{module}.{name}")
        return missing(module, name)

    return __getattr__


class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Last on `sys.meta_path`: makes a stub of every `<package>.*` module the shim does not have yet."""

    def __init__(self, package: str) -> None:
        self.package = package

    def find_spec(self, fullname: str, path: object, target: object = None) -> importlib.machinery.ModuleSpec | None:
        if not fullname.startswith(f"{self.package}."):
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> None:
        return None

    def exec_module(self, module: types.ModuleType) -> None:
        module.__getattr__ = attribute(module.__name__)


def package(name: str) -> object:
    """For a shim package's `__init__.py`: stub out missing modules and names. Returns its `__getattr__`."""
    if not any(isinstance(finder, _Finder) and finder.package == name for finder in sys.meta_path):
        sys.meta_path.append(_Finder(name))
    return attribute(name)
