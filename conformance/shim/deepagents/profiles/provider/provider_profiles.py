"""Provider profile declarations. Blood chooses what is looked up and how two layer; Python runs the callables."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from deepagents._blood import call
from deepagents.profiles._wire import _unwire, _wire

logger = logging.getLogger(__name__)


def _rpc(method, **params):
    return call("profiles.provider." + method, **params)


@dataclass(frozen=True)
class ProviderProfile:
    init_kwargs: Mapping[str, Any] = field(default_factory=dict)
    pre_init: Callable[[str], None] | None = None
    init_kwargs_factory: Callable[[], dict[str, Any]] | None = None

    def __post_init__(self):
        if not isinstance(self.init_kwargs, MappingProxyType):
            object.__setattr__(self, "init_kwargs", MappingProxyType(dict(self.init_kwargs)))


_PROVIDER_PROFILES: dict[str, ProviderProfile] = {}


def _ensure_provider_profiles_loaded():
    from deepagents.profiles._builtin_profiles import _ensure_builtin_profiles_loaded

    _ensure_builtin_profiles_loaded()


def _register_provider_profile_impl(key, profile):
    existing = _PROVIDER_PROFILES.get(key)
    message = _rpc("register", key=key, exists=existing is not None)["message"]
    if existing is not None:
        logger.info("%s", message)
        profile = _merge_provider_profiles(existing, profile)
    _PROVIDER_PROFILES[key] = profile


def register_provider_profile(key, profile):
    _ensure_provider_profiles_loaded()
    _register_provider_profile_impl(key, profile)


def get_provider_profile(spec):
    checked = _rpc("check_spec", spec=spec)
    if checked["log"] is not None:
        logger.debug("%s", checked["log"])
    if not checked["wanted"]:
        return None
    _ensure_provider_profiles_loaded()
    found = _rpc("lookup", spec=spec, registered=list(_PROVIDER_PROFILES))
    if found["log"] is not None:
        logger.debug("%s", found["log"])
    profiles = [_PROVIDER_PROFILES[key] for key in found["keys"]]
    if len(profiles) == 2:
        return _merge_provider_profiles(*profiles)
    return profiles[0] if profiles else None


def apply_provider_profile(spec, kwargs=None, *, run_pre_init=True):
    base = dict(kwargs) if kwargs else {}
    profile = get_provider_profile(spec)
    if profile is None:
        logger.debug("%s", _rpc("miss", spec=spec))
        return base
    if run_pre_init and profile.pre_init is not None:
        profile.pre_init(spec)
    produced = profile.init_kwargs_factory() if profile.init_kwargs_factory is not None else None
    refs = {}
    merged = _rpc("compose", init_kwargs=_wire(profile.init_kwargs, refs), factory=None if produced is None else _wire(produced, refs), kwargs=_wire(base, refs))
    return _unwire(merged, refs)


def _chained_pre_init(base, override):
    def chained_pre_init(spec):
        try:
            base(spec)
        except Exception:
            logger.exception("Base pre_init in chained ProviderProfile raised for spec %r; override pre_init will not run.", spec)
            raise
        try:
            override(spec)
        except Exception:
            logger.exception("Override pre_init in chained ProviderProfile raised for spec %r.", spec)
            raise

    return chained_pre_init


def _chained_factory(base, override):
    def chained_factory():
        try:
            first = base()
        except Exception:
            logger.exception("Base init_kwargs_factory in chained ProviderProfile raised; override factory will not run.")
            raise
        try:
            second = override()
        except Exception:
            logger.exception("Override init_kwargs_factory in chained ProviderProfile raised.")
            raise
        refs = {}
        return _unwire(_rpc("compose", init_kwargs=_wire(first, refs), factory=_wire(second, refs)), refs)

    return chained_factory


def _pick(plan, base, override, chain):
    match plan:
        case "chain":
            return chain(base, override)
        case "patch":
            return override
        case "base":
            return base
    return None


def _merge_provider_profiles(base, override):
    refs = {}

    def about(profile):
        return {"init_kwargs": _wire(profile.init_kwargs, refs), "pre_init": profile.pre_init is not None, "factory": profile.init_kwargs_factory is not None}

    plan = _rpc("merge", base=about(base), patch=about(override))
    return ProviderProfile(
        init_kwargs=_unwire(plan["init_kwargs"], refs),
        pre_init=_pick(plan["pre_init"], base.pre_init, override.pre_init, _chained_pre_init),
        init_kwargs_factory=_pick(plan["factory"], base.init_kwargs_factory, override.init_kwargs_factory, _chained_factory),
    )
