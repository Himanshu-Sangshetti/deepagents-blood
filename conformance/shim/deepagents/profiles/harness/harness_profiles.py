"""Harness profile declarations. Middleware classes, instances and factories stay in Python and cross as handles."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence, Set
from dataclasses import dataclass, field, fields
from types import MappingProxyType
from typing import Any

from deepagents._blood import call
from deepagents.profiles import _builtin_profiles

logger = logging.getLogger(__name__)


def _rpc(method, **params):
    return call("profiles.harness." + method, **params)


def _text(value):
    return value if isinstance(value, str) else None


def _host(value, refs):
    refs[id(value)] = value
    about = {"__host__": id(value), "type": type(value).__name__, "repr": repr(value), "class": isinstance(value, type),
             "name": _text(getattr(value, "__name__", None)), "alias": _text(getattr(value, "serialized_name", None))}
    match value:
        case type():
            pass
        case GeneralPurposeSubagentProfile():
            about["fields"] = {f.name: _wire(getattr(value, f.name), refs) for f in fields(GeneralPurposeSubagentProfile)}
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


def _extra(extra, refs):
    refs[id(extra)] = extra
    return {"__host__": id(extra), "callable": callable(extra), "filled": bool(extra)}


@dataclass(frozen=True)
class GeneralPurposeSubagentProfile:
    enabled: bool | None = None
    description: str | None = None
    system_prompt: str | None = None

    def to_dict(self):
        refs = {}
        return _unwire(_rpc("subagent_dump", data=_wire(self, refs)), refs)

    @classmethod
    def from_dict(cls, data):
        refs = {}
        return cls(**_unwire(_rpc("subagent_parse", data=_wire(data, refs)), refs))


@dataclass(frozen=True)
class _Fields:
    base_system_prompt: str | None = None
    system_prompt_suffix: str | None = None
    tool_description_overrides: Mapping[str, str] = field(default_factory=dict)
    excluded_tools: frozenset[str] = frozenset()
    excluded_middleware: frozenset[type | str] = frozenset()

    def __post_init__(self):
        tools = self.tool_description_overrides
        if not isinstance(tools, MappingProxyType):
            object.__setattr__(self, "tool_description_overrides", MappingProxyType(dict(tools)))
        _rpc("check_exclusions", entries=_wire(list(self.excluded_middleware), {}), runtime=isinstance(self, HarnessProfile))


@dataclass(frozen=True)
class HarnessProfileConfig(_Fields):
    general_purpose_subagent: GeneralPurposeSubagentProfile | None = None

    def to_dict(self):
        refs = {}
        return _unwire(_rpc("config_dump", data=_pack(self, refs)), refs)

    @classmethod
    def from_dict(cls, data):
        refs = {}
        return cls(**_arguments(_rpc("config_parse", data=_wire(data, refs)), refs))

    def to_harness_profile(self):
        refs = {}
        return _profile(_rpc("runtime", data=_pack(self, refs)), refs)

    @classmethod
    def from_harness_profile(cls, profile):
        refs = {}
        return cls(**_arguments(_rpc("config_export", data=_pack(profile, refs)), refs))


@dataclass(frozen=True)
class HarnessProfile(_Fields):
    extra_middleware: Sequence[Any] | Callable[[], Sequence[Any]] = ()
    general_purpose_subagent: GeneralPurposeSubagentProfile | None = None

    def __post_init__(self):
        if not callable(self.extra_middleware):
            object.__setattr__(self, "extra_middleware", tuple(self.extra_middleware))
        super().__post_init__()

    def materialize_extra_middleware(self):
        return _resolve(self.extra_middleware)


def _arguments(data, refs):
    """Constructor arguments. Blood sends its own sets as lists, and a subagent profile it made as plain fields."""
    arguments = _unwire(data, refs)
    for name in ("excluded_tools", "excluded_middleware"):
        if isinstance(data[name], list):
            arguments[name] = frozenset(arguments[name])
    match data["general_purpose_subagent"]:
        case {"__host__": _}:
            pass
        case dict():
            arguments["general_purpose_subagent"] = GeneralPurposeSubagentProfile(**arguments["general_purpose_subagent"])
    return arguments


def _pack(profile, refs):
    """A profile for Blood. `ref` lets one that comes back unchanged be the same object."""
    refs[id(profile)] = profile
    data = {name: _wire(value, refs) for name, value in vars(profile).items()}
    if "extra_middleware" in data:
        data["extra_middleware"] = _extra(profile.extra_middleware, refs)
    return {**data, "ref": id(profile)}


def _profile(data, refs):
    match data:
        case None:
            return None
        case {"ref": ref}:
            return refs[ref]
        case {"extra_middleware": extra}:
            arguments = _arguments(data, refs)
            return HarnessProfile(**{**arguments, "extra_middleware": _merged(extra, refs)})
        case _:
            return HarnessProfile(**data)


def _resolve(extra):
    return list(extra() if callable(extra) else extra)


def _merged(plan, refs):
    match plan:
        case {"merge": [base, patch]}:
            return _factory(_unwire(base, refs), _unwire(patch, refs))
        case _:
            return _unwire(plan, refs)


def _factory(base, patch):
    def merged_middleware():
        refs = {}

        def instances(source):
            found = _resolve(source)
            refs.update((id(m), m) for m in found)
            return [{"id": id(m), "class": id(type(m))} for m in found]

        return [refs[i] for i in _rpc("merge_instances", base=instances(base), patch=instances(patch))]

    return merged_middleware


def _apply_profile_prompt(profile, base_prompt):
    return _rpc("prompt", profile=_pack(profile, {}), base=base_prompt)


def _merge_profiles(base, override):
    refs = {}
    return _profile(_rpc("merge", base=_pack(base, refs), patch=_pack(override, refs)), refs)


def _merge_middleware(base_middleware, override_middleware):
    refs = {}
    return _merged(_rpc("merge_extra", base=_extra(base_middleware, refs), patch=_extra(override_middleware, refs)), refs)


_HARNESS_PROFILES: dict[str, HarnessProfile] = {}


def _registry(refs):
    return {key: _pack(profile, refs) for key, profile in _HARNESS_PROFILES.items()}


def _ensure_harness_profiles_loaded():
    _builtin_profiles._ensure_builtin_profiles_loaded()


def _register_harness_profile_impl(key, profile):
    refs = {}
    stored = _rpc("register", key=key, profile=_pack(profile, refs), registry=_registry(refs))
    for message in stored["logs"]:
        logger.info(message)
    _HARNESS_PROFILES[key] = _profile(stored["profile"], refs)


def register_harness_profile(key, profile):
    _ensure_harness_profiles_loaded()
    _register_harness_profile_impl(key, profile)


def _has_any_harness_profile():
    _ensure_harness_profiles_loaded()
    return _rpc("has_any", registry=_registry({}), bootstrap=list(_builtin_profiles._BOOTSTRAP_HARNESS_KEYS))


def _found(reply, refs):
    for message in reply["logs"]:
        logger.debug(message)
    return _profile(reply["profile"], refs)


def _get_harness_profile(spec):
    _ensure_harness_profiles_loaded()
    refs = {}
    return _found(_rpc("get", spec=spec, registry=_registry(refs)), refs)


def _harness_profile_for_model(model, spec):
    _ensure_harness_profiles_loaded()
    refs = {}
    known = dict(spec=spec, registry=_registry(refs), model_type=type(model).__name__)
    reply = _rpc("for_model", **known)
    if "inspect" in reply:
        from deepagents._models import get_model_identifier, get_model_provider

        reply = _rpc("for_model", **known, inspected=True, identifier=get_model_identifier(model), provider=get_model_provider(model))
    return _found(reply, refs)
