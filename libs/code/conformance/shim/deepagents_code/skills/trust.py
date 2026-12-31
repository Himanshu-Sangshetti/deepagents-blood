"""The trust store for skill directories. Answered by libs/code/src/skills/trust.blood."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, Literal, TypedDict

import libshim

rpc = libshim.rpc(__name__)
__getattr__ = libshim.attribute(__name__)
logger = logging.getLogger(__name__)


class JSONDecodeError(json.JSONDecodeError):
    """What Blood's `JSONDecodeError` is raised as: its message already says where."""

    def __init__(self, message: str) -> None:
        super().__init__(message, "", 0)
        self.args = (message,)

    def __str__(self) -> str:
        return self.args[0]


rpc.blood.raises(JSONDecodeError)

SKILL_TRUST_INTERRUPT_TYPE: Literal["skill_trust"] = "skill_trust"


class SkillTrustRequest(TypedDict):
    type: Literal["skill_trust"]
    skill: str
    directory: str


class RevokeResult(Enum):
    REMOVED = "removed"
    NOT_FOUND = "not_found"
    ERROR = "error"


def _call(function: str, *, target: Path | str | None = None, store_path: Path | None = None, **params: Any) -> Any:
    state_dir = None
    if store_path is None:
        # Upstream reads this when it needs it, so that it can be redirected.
        from deepagents_code.model_config import DEFAULT_STATE_DIR  # noqa: PLC0415

        if isinstance(DEFAULT_STATE_DIR, Path):
            state_dir = str(DEFAULT_STATE_DIR)
    reply = rpc(
        function,
        target=None if target is None else str(target),
        store_path=None if store_path is None else str(store_path),
        state_dir=state_dir,
        cwd=os.getcwd(),
        home=os.path.expanduser("~"),
        profile=os.environ.get("DEEPAGENTS_HOME"),
        **params,
    )
    for level, text in reply["logs"]:
        logger.log(getattr(logging, level.upper()), "%s", text)
    return reply["value"]


def parse_skill_trust_request(value: object) -> SkillTrustRequest | None:
    payload = None
    if isinstance(value, Mapping) and isinstance(value, dict):
        payload = {k: v for k, v in value.items() if k in ("type", "skill", "directory") and isinstance(v, str)}
    found = _call("parse_skill_trust_request", payload=payload)
    if found is None:
        return None
    return SkillTrustRequest(type=SKILL_TRUST_INTERRUPT_TYPE, skill=found[0], directory=found[1])


def is_skill_dir_trusted(target_dir: Path | str, *, store_path: Path | None = None) -> bool:
    return _call("is_skill_dir_trusted", target=target_dir, store_path=store_path)


def trust_skill_dir(target_dir: Path | str, *, store_path: Path | None = None) -> bool:
    return _call("trust_skill_dir", target=target_dir, store_path=store_path)


def revoke_skill_dir_trust(target_dir: Path | str, *, store_path: Path | None = None) -> RevokeResult:
    return RevokeResult(_call("revoke_skill_dir_trust", target=target_dir, store_path=store_path))


def clear_trusted_skill_dirs(*, store_path: Path | None = None) -> bool:
    return _call("clear_trusted_skill_dirs", store_path=store_path)


def list_trusted_skill_dirs(*, store_path: Path | None = None, strict: bool = False) -> list[str]:
    return _call("list_trusted_skill_dirs", store_path=store_path, strict=strict)


def list_trusted_skill_dir_entries(*, store_path: Path | None = None, strict: bool = False) -> list[tuple[str, str]]:
    return [(path, at) for path, at in _call("list_trusted_skill_dir_entries", store_path=store_path, strict=strict)]


def load_trusted_skill_dirs(*, store_path: Path | None = None) -> list[Path]:
    return [Path(entry) for entry in _call("load_trusted_skill_dirs", store_path=store_path)]
