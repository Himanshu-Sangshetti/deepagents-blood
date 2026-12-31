"""The bootstrap of built-in and plugin profiles. Python holds the lock and the entry points; Blood words the failures."""

from __future__ import annotations

import logging
import threading
import warnings
from importlib.metadata import EntryPoint, entry_points

from deepagents._blood import call
from deepagents.profiles.harness import _anthropic_haiku_4_5, _anthropic_opus_4_7, _anthropic_sonnet_4_6, _fireworks_kimi_k3p1_pro, _nvidia_nemotron_3_ultra, _openai_codex, _openai_gpt_6_1_sol
from deepagents.profiles.harness.harness_profiles import _HARNESS_PROFILES
from deepagents.profiles.provider import _nvidia, _openai, _openrouter
from deepagents.profiles.provider.provider_profiles import _PROVIDER_PROFILES
logger = logging.getLogger(__name__)



def _message(kind, **about):
    return call("profiles.harness.plugin_message", kind=kind, **about)


def _about(group, ep):
    dist = getattr(ep, "dist", None)
    name = getattr(dist, "name", None) if dist is not None else None
    return {"group": group, "name_repr": repr(ep.name), "dist": name if isinstance(name, str) else None, "value_repr": repr(ep.value)}


_PROVIDER_PROFILE_GROUP = 'deepagents.provider_profiles'
_HARNESS_PROFILE_GROUP = 'deepagents.harness_profiles'
_BOOTSTRAP_HARNESS_KEYS: frozenset[str] = frozenset()
_loaded: bool = False
_BOOTSTRAP_CONDITION = threading.Condition()
_loading_thread_id: int | None = None

def _ensure_builtin_profiles_loaded() -> None:
    global _loaded, _BOOTSTRAP_HARNESS_KEYS, _loading_thread_id
    thread_id = threading.get_ident()
    with _BOOTSTRAP_CONDITION:
        if _loaded:
            return
        if _loading_thread_id == thread_id:
            return
        while _loading_thread_id is not None:
            _BOOTSTRAP_CONDITION.wait()
            if _loaded:
                return
        _loading_thread_id = thread_id
    saved_provider_profiles = dict(_PROVIDER_PROFILES)
    saved_harness_profiles = dict(_HARNESS_PROFILES)
    saved_bootstrap_harness_keys = _BOOTSTRAP_HARNESS_KEYS
    try:
        _nvidia.register()
        _openai.register()
        _openrouter.register()
        _anthropic_opus_4_7.register()
        _anthropic_sonnet_4_6.register()
        _anthropic_haiku_4_5.register()
        _nvidia_nemotron_3_ultra.register()
        _openai_codex.register()
        _openai_gpt_6_1_sol.register()
        _fireworks_kimi_k3p1_pro.register()
        plugins = _discover_profile_plugins()
        _invoke_profile_plugins(_PROVIDER_PROFILE_GROUP, plugins[_PROVIDER_PROFILE_GROUP])
        _invoke_profile_plugins(_HARNESS_PROFILE_GROUP, plugins[_HARNESS_PROFILE_GROUP])
        bootstrap_harness_keys = frozenset(_HARNESS_PROFILES)
    except Exception:
        logger.exception('Built-in profile bootstrap failed; restoring pre-bootstrap registry state.')
        _PROVIDER_PROFILES.clear()
        _PROVIDER_PROFILES.update(saved_provider_profiles)
        _HARNESS_PROFILES.clear()
        _HARNESS_PROFILES.update(saved_harness_profiles)
        with _BOOTSTRAP_CONDITION:
            _BOOTSTRAP_HARNESS_KEYS = saved_bootstrap_harness_keys
            _loading_thread_id = None
            _BOOTSTRAP_CONDITION.notify_all()
        raise
    with _BOOTSTRAP_CONDITION:
        _BOOTSTRAP_HARNESS_KEYS = bootstrap_harness_keys
        _loaded = True
        _loading_thread_id = None
        _BOOTSTRAP_CONDITION.notify_all()

def _discover_profile_plugins() -> dict[str, list[EntryPoint]]:
    groups = (_PROVIDER_PROFILE_GROUP, _HARNESS_PROFILE_GROUP)
    try:
        all_eps = entry_points()
        return {group: list(all_eps.select(group=group)) for group in groups}
    except Exception as exc:
        msg = _message('enumerate', error_type=type(exc).__name__, error=str(exc))
        logger.warning(msg, exc_info=True)
        warnings.warn(msg, stacklevel=3)
        return {group: [] for group in groups}

def _invoke_profile_plugins(group: str, eps: list[EntryPoint]) -> None:
    for ep in eps:
        try:
            register = ep.load()
        except Exception as exc:
            msg = _message('load', **_about(group, ep), error_type=type(exc).__name__, error=str(exc))
            logger.exception(msg)
            warnings.warn(msg, stacklevel=2)
            continue
        if not callable(register):
            msg = _message('not_callable', **_about(group, ep))
            logger.error(msg)
            warnings.warn(msg, stacklevel=2)
            continue
        try:
            register()
        except Exception as exc:
            msg = _message('raised', **_about(group, ep), error_type=type(exc).__name__, error=str(exc))
            logger.exception(msg)
            warnings.warn(msg, stacklevel=2)
