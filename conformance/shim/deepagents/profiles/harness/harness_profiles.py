"""Harness profile declarations. Middleware classes, instances and factories stay in Python and cross as handles."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from deepagents._blood import call
from deepagents.profiles import _builtin_profiles

logger = logging.getLogger(__name__)


def _rpc(method, **params):
    return call("profiles.harness." + method, **params)


def _text(value):
    return value if isinstance(value, str) else None


def _host(value, refs, **about):
    refs[id(value)] = value
    return {"__host__": id(value), "type": type(value).__name__, "repr": repr(value), **about}


def _wire(value, refs):
    """JSON for Blood. What JSON cannot carry stays in `refs` and crosses as a handle."""
    match value:
        case None | str() | int():
            return value
        case Mapping():
            return {str(k): _wire(v, refs) for k, v in value.items()}
        case list():
            return [_wire(v, refs) for v in value]
        case tuple() | set() | frozenset():
            return _host(value, refs, items=[_wire(v, refs) for v in value])
        case _:
            return _host(value, refs, name=_text(getattr(value, "__name__", None)),
                         alias=_text(getattr(value, "serialized_name", None)), **{"class": isinstance(value, type)})


def _unwire(value, refs):
    match value:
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


def _config_rpc(method, data, refs):
    tools = data.get("tool_description_overrides")
    keys = _wire(list(tools), refs) if isinstance(tools, Mapping) else []
    return _unwire(_rpc(method, data=_wire(data, refs), tool_keys=keys), refs)


@dataclass(frozen=True)
class GeneralPurposeSubagentProfile:
    enabled: bool | None = None
    description: str | None = None
    system_prompt: str | None = None

    def to_dict(self):
        refs = {}
        return _unwire(_rpc("subagent_dump", data=_wire(vars(self), refs)), refs)

    @classmethod
    def from_dict(cls, data):
        return cls(**_rpc("subagent_parse", data=_wire(data, {})))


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
        return _config_rpc("config_dump", _fields(self), {})

    @classmethod
    def from_dict(cls, data):
        return cls(**_arguments(_config_rpc("config_parse", data, {})))

    def to_harness_profile(self):
        refs = {}
        return _profile(_rpc("runtime", data=_pack(self, refs)), refs)

    @classmethod
    def from_harness_profile(cls, profile):
        refs = {}
        data = _fields(profile)
        data["extra_middleware"] = _extra(profile.extra_middleware, refs)
        return cls(**_arguments(_config_rpc("config_export", data, refs)))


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


def _fields(profile):
    data = vars(profile).copy()
    if profile.general_purpose_subagent is not None:
        data["general_purpose_subagent"] = vars(profile.general_purpose_subagent)
    return data


def _arguments(data):
    for name in ("excluded_tools", "excluded_middleware"):
        data[name] = frozenset(data[name])
    if data["general_purpose_subagent"] is not None:
        data["general_purpose_subagent"] = GeneralPurposeSubagentProfile(**data["general_purpose_subagent"])
    return data


def _pack(profile, refs):
    """A profile for Blood. `ref` lets one that comes back unchanged be the same object."""
    refs[id(profile)] = profile
    data = _fields(profile)
    if "extra_middleware" in data:
        data["extra_middleware"] = _extra(data["extra_middleware"], refs)
    return {**_wire(data, refs), "ref": id(profile)}


def _profile(data, refs):
    match data:
        case None:
            return None
        case {"ref": ref}:
            return refs[ref]
        case {"extra_middleware": extra}:
            arguments = _arguments(_unwire(data, refs))
            return HarnessProfile(**{**arguments, "extra_middleware": _merged(extra, refs)})
        case _:
            return HarnessProfile(**data)


def _resolve(extra):
    return list(extra() if _rpc("is_factory", extra=_extra(extra, {})) else extra)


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
