from deepagents._blood import call
from deepagents.profiles.provider.provider_profiles import ProviderProfile, _register_provider_profile_impl


def register():
    _register_provider_profile_impl("openai", ProviderProfile(init_kwargs=call("profiles.provider.openai_kwargs")))
