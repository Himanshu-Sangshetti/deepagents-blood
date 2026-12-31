"""Stand-ins for everything upstream has and Blood does not, yet.

Upstream test files import dozens of names at the top. Without stubs, one missing name would keep a
whole file from being collected. With them, only the tests that use the name fail.
"""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import os
import sys
import types

from deepagents._blood import NotPortedError, call


class _Missing(type):
    """Using a missing name fails; naming it in an annotation, a base class or a tuple does not."""

    def __call__(cls, *args: object, **kwargs: object) -> object:
        raise NotPortedError(f"{cls.__module__}.{cls.__qualname__} is not ported to Blood")

    def __getattr__(cls, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        return missing(cls.__module__, f"{cls.__qualname__}.{name}")

    def __iter__(cls) -> object:
        raise NotPortedError(f"{cls.__module__}.{cls.__qualname__} is not ported to Blood")

    def __getitem__(cls, item: object) -> object:
        return cls


def missing(module: str, name: str) -> type:
    return _Missing(name, (), {"__module__": module, "__qualname__": name})


def attribute(module: str, answered: dict[str, str] | None = None):
    """A module `__getattr__` that answers with stubs, so a half-ported module can still be imported.

    `answered` maps names to the Blood method that answers them, asked again on every read.
    """

    def __getattr__(name: str) -> object:
        if answered and name in answered:
            return call(answered[name])
        if name.startswith("__"):
            raise AttributeError(name)
        if _is_submodule(module, name):
            return importlib.import_module(f"{module}.{name}")
        return missing(module, name)

    return __getattr__


def _is_submodule(module: str, name: str) -> bool:
    """Whether `from module import name` should load a file of this package instead of getting a stub."""
    return any(
        os.path.isfile(os.path.join(root, f"{name}.py")) or os.path.isdir(os.path.join(root, name))
        for root in getattr(sys.modules.get(module), "__path__", ())
    )


# Upstream's modules that have no file here. Any other unknown name fails to import, as it does upstream.
_UNPORTED = frozenset(
    f"deepagents.{name}"
    for name in (
        "_excluded_middleware",
        "backends._posix_process",
        "backends._windows_process",
        "middleware._overflow_clip",
        "middleware._skill_tools",
        "middleware._state",
    )
)


class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Last on `sys.meta_path`: answers the imports of upstream's modules that are not ported."""

    def find_spec(self, fullname: str, path: object, target: object = None) -> importlib.machinery.ModuleSpec | None:
        if fullname not in _UNPORTED:
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> None:
        return None

    def exec_module(self, module: types.ModuleType) -> None:
        module.__getattr__ = attribute(module.__name__)


def install() -> None:
    sys.meta_path.append(_Finder())
