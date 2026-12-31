"""Registering a built-in harness profile as Blood describes it."""

from __future__ import annotations

from deepagents._blood import call
from deepagents.profiles.harness.harness_profiles import GeneralPurposeSubagentProfile, HarnessProfile, _register_harness_profile_impl


def _todo_middleware():
    from langchain.agents.middleware import TodoListMiddleware

    return [TodoListMiddleware()]


def _nemotron_middleware():
    from deepagents.profiles.harness._nvidia_nemotron_3_ultra import _build_extra_middleware

    return _build_extra_middleware()


_FACTORIES = {"todo": _todo_middleware, "nemotron": _nemotron_middleware}


def register_builtin(name):
    entry = call("profiles.harness.builtin", name=name)
    fields = dict(entry["profile"])
    if subagent := fields.get("general_purpose_subagent"):
        fields["general_purpose_subagent"] = GeneralPurposeSubagentProfile(**subagent)
    if extra := entry["extra_middleware"]:
        fields["extra_middleware"] = _FACTORIES[extra]
    profile = HarnessProfile(**fields)
    for key in entry["keys"]:
        _register_harness_profile_impl(key, profile)
