from deepagents import _stubs
from deepagents._blood import call
from deepagents.profiles.provider.provider_profiles import ProviderProfile, _register_provider_profile_impl

__getattr__ = _stubs.attribute(
    __name__,
    {"_NVIDIA_BILLING_ORIGIN_HEADER": "profiles.provider.nvidia_header", "_NVIDIA_APP_ORIGIN": "profiles.provider.nvidia_origin"},
)


def _nvidia_attribution_kwargs():
    return call("profiles.provider.nvidia_kwargs")


def register():
    _register_provider_profile_impl("nvidia", ProviderProfile(init_kwargs_factory=_nvidia_attribution_kwargs))
