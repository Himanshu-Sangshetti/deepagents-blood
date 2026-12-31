"""The slash-command registry. Answered by libs/code/src/command_registry.blood."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Literal, NamedTuple

import libshim

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)


class BypassTier(StrEnum):
    ALWAYS = "always"
    CONNECTING = "connecting"
    IMMEDIATE_UI = "immediate_ui"
    SIDE_EFFECT_FREE = "side_effect_free"
    QUEUED = "queued"


class CommandEntry(NamedTuple):
    name: str
    description: str
    hidden_keywords: str
    argument_hint: str
    display_name: str = ""
    aliases: tuple[str, ...] = ()

    def label(self) -> str:
        return self.display_name or self.name


def _entry(reply: dict) -> CommandEntry:
    return CommandEntry(**{**reply, "aliases": tuple(reply["aliases"])})


@dataclass(frozen=True, slots=True, kw_only=True)
class SlashCommand:
    name: str
    description: str
    bypass_tier: BypassTier
    immediate_args: tuple[str, ...] = ()
    hidden_keywords: str = ""
    argument_hint: str = ""
    aliases: tuple[str, ...] = ()
    experimental: bool = False
    session: Literal["any", "local", "hosted"] = "any"
    hosted_description: str = ""
    hosted_argument_hint: str | None = None

    def to_entry(self, *, hosted: str | None = None) -> CommandEntry:
        return _entry(rpc("to_entry", command=asdict(self), hosted=hosted))


_TABLES = rpc("tables")
COMMANDS: tuple[SlashCommand, ...] = tuple(
    SlashCommand(
        **{
            **c,
            "bypass_tier": BypassTier(c["bypass_tier"]),
            "immediate_args": tuple(c["immediate_args"]),
            "aliases": tuple(c["aliases"]),
        }
    )
    for c in _TABLES["commands"]
)
_BY_NAME = {command.name: command for command in COMMANDS}
COMPACT_CONTEXT = _BY_NAME["/compact"]
RESUME_THREAD = _BY_NAME["/resume"]
CONTEXT_DOCTOR = _BY_NAME["/context-doctor"]
MCP = _BY_NAME["/mcp"]
RECAP = _BY_NAME["/recap"]
SELECT_MODEL = _BY_NAME["/model"]
PROMPTS = _BY_NAME["/prompts"]

ALWAYS_IMMEDIATE: frozenset[str] = frozenset(_TABLES["always"])
BYPASS_WHEN_CONNECTING: frozenset[str] = frozenset(_TABLES["connecting"])
IMMEDIATE_UI: frozenset[str] = frozenset(_TABLES["immediate_ui"])
IMMEDIATE_UI_ARG_FORMS: dict[str, str] = _TABLES["arg_forms"]
SIDE_EFFECT_FREE: frozenset[str] = frozenset(_TABLES["side_effect_free"])
QUEUE_BOUND: frozenset[str] = frozenset(_TABLES["queued"])
HIDDEN_COMMANDS: frozenset[str] = frozenset(_TABLES["hidden"])
STARTUP_RECOVERY_COMMANDS: frozenset[str] = frozenset(_TABLES["startup_recovery"])
ALL_CLASSIFIED: frozenset[str] = (
    ALWAYS_IMMEDIATE | BYPASS_WHEN_CONNECTING | IMMEDIATE_UI | SIDE_EFFECT_FREE | QUEUE_BOUND | HIDDEN_COMMANDS
)


def resolve_slash_command(name: str) -> SlashCommand | None:
    found = rpc("resolve", name=name)
    return None if found is None else _BY_NAME[found]


def get_slash_commands(*, hosted: str | None = None) -> list[CommandEntry]:
    experimental = os.environ.get("DEEPAGENTS_CODE_EXPERIMENTAL")
    return [_entry(e) for e in rpc("get_slash_commands", hosted=hosted, experimental=experimental)]


def parse_skill_command(command: str) -> tuple[str, str]:
    name, args = rpc("parse_skill_command", command=command)
    return name, args


def build_skill_commands(skills: list) -> list[CommandEntry]:
    wanted = [{k: skill.get(k) for k in ("name", "description", "source")} for skill in skills]
    return [_entry(e) for e in rpc("build_skill_commands", skills=wanted)]
