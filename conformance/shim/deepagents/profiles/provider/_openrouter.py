from __future__ import annotations

import logging
import os
from importlib.metadata import PackageNotFoundError, version as pkg_version

from deepagents import _stubs
from deepagents._blood import call
from deepagents.profiles.provider.provider_profiles import ProviderProfile, _register_provider_profile_impl

logger = logging.getLogger(__name__)

__getattr__ = _stubs.attribute(
    __name__,
    {
        "_OPENROUTER_ALLOW_AZURE_ENV": "profiles.provider.openrouter_allow_azure_env",
        "_OPENROUTER_APP_URL": "profiles.provider.openrouter_app_url",
        "_OPENROUTER_APP_TITLE": "profiles.provider.openrouter_app_title",
        "OPENROUTER_MIN_VERSION": "profiles.provider.openrouter_min_version",
    },
)


def _openrouter_attribution_kwargs():
    env = {name: value for name, value in os.environ.items() if name.startswith(("OPENROUTER_", "DEEPAGENTS_OPENROUTER_"))}
    return call("profiles.provider.openrouter_kwargs", env=env)


def check_openrouter_version():
    try:
        installed = pkg_version("langchain-openrouter")
    except PackageNotFoundError:
        installed = None
    warning = call("profiles.provider.check_openrouter_version", installed=installed)["warning"]
    if warning is not None:
        logger.warning("%s", warning)


def register():
    _register_provider_profile_impl(
        "openrouter",
        ProviderProfile(pre_init=lambda _spec: check_openrouter_version(), init_kwargs_factory=_openrouter_attribution_kwargs),
    )
