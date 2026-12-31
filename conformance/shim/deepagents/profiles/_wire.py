"""Python values on their way to Blood and back. What JSON cannot carry stays here and crosses as a handle."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Set
from dataclasses import fields


def _text(value):
    return value if isinstance(value, str) else None


def _host(value, refs):
    refs[id(value)] = value
    about = {"__host__": id(value), "type": type(value).__name__, "repr": repr(value), "class": isinstance(value, type),
             "name": _text(getattr(value, "__name__", None)), "alias": _text(getattr(value, "serialized_name", None))}
    subagent = next((c for c in type(value).__mro__ if c.__name__ == "GeneralPurposeSubagentProfile"), None)
    match value:
        case type():
            pass
        case _ if subagent:
            about["fields"] = {f.name: _wire(getattr(value, f.name), refs) for f in fields(subagent)}
        case Mapping():
            about["pairs"] = [[_wire(k, refs), _wire(v, refs)] for k, v in value.items()]
        case Collection():
            about["items"] = [_wire(v, refs) for v in value]
            about["set"] = isinstance(value, Set)
            about["listed"] = isinstance(value, (tuple, set, frozenset))
    return about


def _wire(value, refs):
    """JSON for Blood. What JSON cannot carry stays in `refs` and crosses as a handle."""
    match value:
        case None | str() | int():
            return value
        case list():
            return [_wire(v, refs) for v in value]
        case _:
            return _host(value, refs)


def _unwire(value, refs):
    match value:
        case {"__host__": None, "pairs": pairs}:
            return {_unwire(k, refs): _unwire(v, refs) for k, v in pairs}
        case {"__host__": ref}:
            return refs[ref]
        case dict():
            return {k: _unwire(v, refs) for k, v in value.items()}
        case list():
            return [_unwire(v, refs) for v in value]
        case _:
            return value
