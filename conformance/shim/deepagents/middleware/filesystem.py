"""The permission part of `deepagents.middleware.filesystem`, answered by Blood. The middleware itself is not ported."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

from deepagents import _blood, _stubs
from deepagents.backends.composite import CompositeBackend
from deepagents.backends.filesystem import FilesystemBackend

__getattr__ = _stubs.attribute(__name__)

FilesystemOperation = Literal["read", "write"]
FsToolName = Literal["ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "execute"]


@dataclass
class FilesystemPermission:
    operations: list[FilesystemOperation]
    paths: list[str]
    mode: Literal["allow", "deny", "interrupt"] = "allow"

    def __post_init__(self) -> None:
        _blood.call("middleware.permissions.check_rule", **vars(self))


def _backend_param(backend: object) -> dict[str, Any] | None:
    """What Blood needs to know to resolve links: which part of a backend is on this machine's disk."""
    if backend is None:
        return None
    if isinstance(backend, CompositeBackend):
        return {
            "kind": "composite",
            "default": _backend_param(backend.default),
            "routes": [{"prefix": prefix, "backend": _backend_param(b)} for prefix, b in backend.sorted_routes],
        }
    if isinstance(backend, FilesystemBackend):
        return {"kind": "disk", "root_dir": str(backend.cwd), "virtual_mode": backend.virtual_mode}
    return {"kind": "virtual"}


def _with_rules(method: str, rules: list[FilesystemPermission], backend: object = None, **params: Any) -> Any:
    return _blood.call(
        f"middleware.{method}", rules=[vars(rule) for rule in rules], backend=_backend_param(backend), **params
    )


def _check_fs_permission(rules, operation, path):
    return _with_rules("permissions.check", rules, operation=operation, path=path)


def _resolve_real_path(backend, path):
    return _with_rules("permissions.resolve", [], backend, path=path)


def _permission_error(rules, operation, backend, validated_path):
    return _with_rules("permissions.permission_error", rules, backend, operation=operation, path=validated_path)


def _resolved_permission_error(rules, operation, backend, validated_path):
    return _with_rules("permissions.resolved_error", rules, backend, operation=operation, path=validated_path)


def _delete_permission_error(rules, backend, validated_path, *, has_descendants):
    return _with_rules(
        "permissions.delete_error", rules, backend, path=validated_path, has_descendants=has_descendants
    )


def _is_denied(rules, operation, path, backend, scope=None):
    return _with_rules("permissions.is_denied", rules, backend, operation=operation, path=path, scope=scope)


def _bulk_scope(rules, backend, path, pattern=None):
    return _with_rules("fs_interrupt.bulk_scope", rules, backend, path=path, pattern=pattern)


def _delete_target_may_have_descendants(backend, target, *, permissions_configured):
    host = _blood.Host({"ls": lambda params, _next: asdict(backend.ls(params["path"]))})
    return _blood.call(
        "middleware.permissions.may_have_descendants",
        host=host,
        path=target,
        permissions_configured=permissions_configured,
    )


async def _adelete_target_may_have_descendants(backend, target, *, permissions_configured):
    async def als(params, _next):
        return asdict(await backend.als(params["path"]))

    return await _blood.acall(
        "middleware.permissions.may_have_descendants",
        host=_blood.Host({"ls": als}),
        path=target,
        permissions_configured=permissions_configured,
    )


def _find_delete_deny_patterns(rules, target, *, has_descendants=True):
    return _with_rules("permissions.delete_denials", rules, path=target, has_descendants=has_descendants)


def _filter_paths_by_permission(rules, operation, paths, *, backend=None):
    return _with_rules("permissions.filter", rules, backend, operation=operation, items=paths)


def _filter_file_infos_by_permission(rules, infos, *, operation, backend=None, scope=None):
    return _with_rules("permissions.filter", rules, backend, operation=operation, items=infos, scope=scope)


def _filter_grep_matches_by_permission(rules, matches, *, operation, backend=None, scope=None):
    return _with_rules("permissions.filter", rules, backend, operation=operation, items=matches, scope=scope)


def _apply_permissions_to_ls_results(rules, entries, *, backend=None, scope=None):
    return _with_rules("permissions.result_paths", rules, backend, items=entries, scope=scope)


def _apply_permissions_to_glob_results(rules, matches, *, backend=None, scope=None):
    return _with_rules("permissions.result_paths", rules, backend, items=matches, scope=scope)


def _all_paths_scoped_to_routes(rules, backend):
    return _with_rules("permissions.scoped_to_routes", rules, backend)
