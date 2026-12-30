"""Only the environment variable's name, which the fixture of `test_models.py` clears before every test."""

from deepagents import _stubs

__getattr__ = _stubs.attribute(__name__, {"_OPENROUTER_ALLOW_AZURE_ENV": "profiles.provider.openrouter_allow_azure_env"})
