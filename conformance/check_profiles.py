"""Harness profiles keep the caller's own objects on their way through Blood, and drop nothing."""

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "shim"))

from deepagents.profiles.harness import harness_profiles
from deepagents.profiles.harness.harness_profiles import GeneralPurposeSubagentProfile, HarnessProfile, HarnessProfileConfig, _merge_profiles


@dataclass(frozen=True)
class Extended(GeneralPurposeSubagentProfile):
    extra: int = 1


def raised(function, *args) -> str:
    try:
        function(*args)
    except Exception as error:  # noqa: BLE001
        return f"{type(error).__name__}: {error}"
    return "nothing"


def check_subagents() -> None:
    for sub in (GeneralPurposeSubagentProfile(description="d"), Extended(enabled=True)):
        profile = HarnessProfile(general_purpose_subagent=sub)
        assert _merge_profiles(profile, HarnessProfile()).general_purpose_subagent is sub
        assert _merge_profiles(HarnessProfile(), profile).general_purpose_subagent is sub
        assert type(_merge_profiles(profile, profile).general_purpose_subagent) is GeneralPurposeSubagentProfile
        assert HarnessProfileConfig.from_harness_profile(profile).general_purpose_subagent is sub
        config = HarnessProfileConfig(general_purpose_subagent=sub, tool_description_overrides={"ls": "x"})
        runtime = config.to_harness_profile()
        assert runtime.general_purpose_subagent is sub
        assert runtime.tool_description_overrides is config.tool_description_overrides
        harness_profiles._HARNESS_PROFILES.clear()
        harness_profiles.register_harness_profile("p", config)
        assert harness_profiles._get_harness_profile("p:m").general_purpose_subagent is sub


def check_mappings() -> None:
    for tools in ({"__host__": "d"}, {"b": "1"}):
        assert HarnessProfileConfig.from_dict({"tool_description_overrides": tools}).to_dict() == {"tool_description_overrides": tools}
        assert HarnessProfileConfig(tool_description_overrides=tools).to_harness_profile().tool_description_overrides == tools
    base, patch = HarnessProfile(tool_description_overrides={1: "1", "b": "1"}), HarnessProfile(tool_description_overrides={"1": "2", "b": None})
    assert _merge_profiles(base, patch).tool_description_overrides == {1: "1", "b": None, "1": "2"}


def check_exclusions() -> None:
    keys = {"b": 1, "a": 1}.keys()
    assert HarnessProfileConfig(excluded_tools=keys).to_dict() == {"excluded_tools": ["a", "b"]}
    assert _merge_profiles(HarnessProfile(excluded_tools=keys), HarnessProfile(excluded_tools=frozenset({"c"}))).excluded_tools == {"a", "b", "c"}
    refused = raised(_merge_profiles, HarnessProfile(excluded_tools=frozenset({"b"})), HarnessProfile(excluded_tools="execute"))
    assert refused == "TypeError: unsupported operand type(s) for |: 'frozenset' and 'str'"


def check_not_mappings() -> None:
    for data in (None, [], "", "abc", 5):
        for profile in (GeneralPurposeSubagentProfile, HarnessProfileConfig):
            assert raised(profile.from_dict, data) == f"AttributeError: '{type(data).__name__}' object has no attribute 'keys'"


if __name__ == "__main__":
    check_subagents()
    check_mappings()
    check_exclusions()
    check_not_mappings()
