"""`deepagents.middleware._fs_interrupt`, answered by Blood."""

from __future__ import annotations

from langchain.agents.middleware import InterruptOnConfig

from deepagents import _stubs
from deepagents.middleware.filesystem import _with_rules

__getattr__ = _stubs.attribute(__name__)


def _make_fs_when_predicate(rules, operation, path_arg_name, scope, pattern_arg_name=None, backend=None):
    def when(req) -> bool:
        args = req.tool_call.get("args", {})
        return _with_rules(
            "fs_interrupt.fires",
            rules,
            backend,
            operation=operation,
            scope=scope,
            path=args.get(path_arg_name),
            pattern=args.get(pattern_arg_name),
        )

    return when


def _build_interrupt_on_from_permissions(rules, backend=None):
    return {
        tool["tool"]: InterruptOnConfig(
            allowed_decisions=tool["allowed_decisions"],
            when=_make_fs_when_predicate(
                rules, tool["operation"], tool["path_arg"], tool["scope"], tool["pattern_arg"], backend
            ),
        )
        for tool in _with_rules("fs_interrupt.tools", rules)
    }
