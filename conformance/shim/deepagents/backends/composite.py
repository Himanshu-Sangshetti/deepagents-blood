"""`deepagents.backends.composite`, answered by Blood.

Blood picks the backend for each path and merges what the backends answer. This module calls the backend Blood names,
keeps the object it returned, and hands back that object or one made from Blood's data.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from deepagents import _blood, _stubs
from deepagents.backends.protocol import (
    BackendProtocol,
    DeleteResult,
    EditResult,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    SandboxBackendProtocol,
    WriteResult,
    _grep_call_kwargs,
    execute_accepts_timeout,
)
from deepagents.backends.state import StateBackend


def _route_for_path(
    *,
    default: BackendProtocol,
    sorted_routes: list[tuple[str, BackendProtocol]],
    path: str,
) -> tuple[BackendProtocol, str, str | None]:
    reply = _blood.call("backends.composite.route", sorted=[prefix for prefix, _ in sorted_routes], path=path)
    at = reply["at"]
    return default if at is None else dict(sorted_routes)[at], reply["path"], at


class _Request:
    """One operation: the callbacks Blood reaches the backends by, and the objects they answered with."""

    def __init__(self, composite: CompositeBackend, name: str, calls: dict[str, Callable[..., Any]]) -> None:
        self.name = name
        self.objects: list[Any] = []
        self.backends = {None: composite.default, **dict(composite.sorted_routes), **composite.routes}
        self.host = _blood.Host({f"child.{op}": self._operation(call) for op, call in calls.items()})
        self.routes = {"sorted": [p for p, _ in composite.sorted_routes], "inserted": list(composite.routes)}

    def _operation(self, call: Callable[..., Any]) -> Callable[..., Any]:
        return lambda params, _next: call(self.backends[params.get("at")], params)

    def keep(self, value: Any) -> dict[str, Any]:
        """What Blood is told about an answer."""
        self.objects.append(value)
        shape = "list" if isinstance(value, list) else "str" if isinstance(value, str) else "result"
        data = asdict(value) if isinstance(value, (LsResult, GrepResult, GlobResult, WriteResult, EditResult, DeleteResult)) else value
        return {"ref": len(self.objects) - 1, "shape": shape, "data": data if shape != "result" or isinstance(data, dict) else None}

    def result(self, reply: dict[str, Any], kind: type) -> Any:
        if "same" not in reply:
            return kind(**reply["data"])
        value = self.objects[reply["same"]]
        if "path" in reply:
            value.path = reply["path"]
        return value

    def run(self, **params: Any) -> Any:
        return _blood.call(f"backends.composite.{self.name}", host=self.host, **self.routes, **params)

    async def arun(self, **params: Any) -> Any:
        return await _blood.acall(f"backends.composite.{self.name}", host=self.host, **self.routes, **params)


class CompositeBackend(BackendProtocol):
    def __init__(
        self,
        default: BackendProtocol | StateBackend,
        routes: dict[str, BackendProtocol],
        *,
        artifacts_root: str = "/",
    ) -> None:
        self.default = default
        self.routes = routes
        order = _blood.call("backends.composite.order", inserted=list(routes))
        self.sorted_routes = [(prefix, routes[prefix]) for prefix in order]
        self.artifacts_root = artifacts_root

    def _get_backend_and_key(self, key: str) -> tuple[BackendProtocol, str]:
        backend, stripped_key, _ = _route_for_path(default=self.default, sorted_routes=self.sorted_routes, path=key)
        return backend, stripped_key

    def _request(self, name: str, op: str, call: Callable[[Any, str | None, Any], Any], *, is_async: bool) -> _Request:
        """A request whose one kind of callback runs `call` with the backend and the path Blood chose."""
        request: _Request

        def sync(backend: Any, params: dict[str, Any]) -> Any:
            return request.keep(call(backend, params.get("path"), params))

        async def wait(backend: Any, params: dict[str, Any]) -> Any:
            return request.keep(await call(backend, params.get("path"), params))

        request = _Request(self, name, {op: wait if is_async else sync})
        return request

    def ls(self, path: str) -> LsResult:
        request = self._request("ls", "ls", lambda b, p, _: b.ls(p), is_async=False)
        return request.result(request.run(path=path), LsResult)

    async def als(self, path: str) -> LsResult:
        request = self._request("ls", "ls", lambda b, p, _: b.als(p), is_async=True)
        return request.result(await request.arun(path=path), LsResult)

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        request = self._request("read", "read", lambda b, p, _: b.read(p, offset=offset, limit=limit), is_async=False)
        return request.result(request.run(file_path=file_path), ReadResult)

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        request = self._request("read", "read", lambda b, p, _: b.aread(p, offset=offset, limit=limit), is_async=True)
        return request.result(await request.arun(file_path=file_path), ReadResult)

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        ignore_case: bool = False,
    ) -> GrepResult:
        def search(backend: Any, at_path: str | None, params: dict[str, Any]) -> Any:
            options = _grep_call_kwargs(type(backend), "grep", max_count=params["max_count"], ignore_case=ignore_case)
            return backend.grep(pattern, at_path, glob, **options)

        request = self._request("grep", "grep", search, is_async=False)
        return request.result(request.run(path=path, max_count=max_count), GrepResult)

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        ignore_case: bool = False,
    ) -> GrepResult:
        def search(backend: Any, at_path: str | None, params: dict[str, Any]) -> Any:
            options = _grep_call_kwargs(type(backend), "agrep", max_count=params["max_count"], ignore_case=ignore_case)
            return backend.agrep(pattern, at_path, glob, **options)

        request = self._request("grep", "grep", search, is_async=True)
        return request.result(await request.arun(path=path, max_count=max_count), GrepResult)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        request = self._request("glob", "glob", lambda b, p, q: b.glob(q["pattern"], p), is_async=False)
        return request.result(request.run(pattern=pattern, path=path), GlobResult)

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        request = self._request("glob", "glob", lambda b, p, q: b.aglob(q["pattern"], p), is_async=True)
        return request.result(await request.arun(pattern=pattern, path=path), GlobResult)

    def write(self, file_path: str, content: str) -> WriteResult:
        request = self._request("write", "write", lambda b, p, _: b.write(p, content), is_async=False)
        return request.result(request.run(file_path=file_path), WriteResult)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        request = self._request("write", "write", lambda b, p, _: b.awrite(p, content), is_async=True)
        return request.result(await request.arun(file_path=file_path), WriteResult)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        request = self._request(
            "edit", "edit", lambda b, p, _: b.edit(p, old_string, new_string, replace_all=replace_all), is_async=False
        )
        return request.result(request.run(file_path=file_path), EditResult)

    async def aedit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        request = self._request(
            "edit", "edit", lambda b, p, _: b.aedit(p, old_string, new_string, replace_all=replace_all), is_async=True
        )
        return request.result(await request.arun(file_path=file_path), EditResult)

    def delete(self, file_path: str) -> DeleteResult:
        def remove(backend: Any, params: dict[str, Any]) -> Any:
            try:
                return request.keep(backend.delete(params["path"]))
            except _blood.NotPortedError:
                raise
            except NotImplementedError:
                return {"unsupported": True}

        request = _Request(self, "delete", {"delete": remove})
        return request.result(request.run(file_path=file_path), DeleteResult)

    async def adelete(self, file_path: str) -> DeleteResult:
        async def remove(backend: Any, params: dict[str, Any]) -> Any:
            try:
                return request.keep(await backend.adelete(params["path"]))
            except _blood.NotPortedError:
                raise
            except NotImplementedError:
                return {"unsupported": True}

        request = _Request(self, "delete", {"delete": remove})
        return request.result(await request.arun(file_path=file_path), DeleteResult)

    def _command(self, run: Callable[[Any, dict[str, Any]], Any], *, is_async: bool) -> _Request:
        request: _Request

        def sync(backend: Any, params: dict[str, Any]) -> Any:
            return request.keep(run(backend, params))

        async def wait(backend: Any, params: dict[str, Any]) -> Any:
            return request.keep(await run(backend, params))

        request = _Request(
            self,
            "execute",
            {
                "accepts_timeout": lambda backend, _: execute_accepts_timeout(type(backend)),
                "execute": wait if is_async else sync,
            },
        )
        return request

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        def run(backend: Any, params: dict[str, Any]) -> Any:
            return backend.execute(command, **({"timeout": timeout} if params["forward_timeout"] else {}))

        request = self._command(run, is_async=False)
        executes = isinstance(self.default, SandboxBackendProtocol)
        return request.result(request.run(executes=executes, has_timeout=timeout is not None), ExecuteResponse)

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:  # noqa: ASYNC109
        def run(backend: Any, params: dict[str, Any]) -> Any:
            return backend.aexecute(command, **({"timeout": timeout} if params["forward_timeout"] else {}))

        request = self._command(run, is_async=True)
        executes = isinstance(self.default, SandboxBackendProtocol)
        return request.result(await request.arun(executes=executes, has_timeout=timeout is not None), ExecuteResponse)

    def _transfer(self, name: str, call: Callable[[Any, dict[str, Any]], Any], *, is_async: bool) -> tuple[_Request, list[Any]]:
        """A request for many files. The bytes stay here: Blood sees paths, and numbers for what was downloaded."""
        contents: list[Any] = []

        def answered(replies: list[Any]) -> list[dict[str, Any]]:
            rows = []
            for reply in replies:
                content = getattr(reply, "content", None)
                if content is not None:
                    contents.append(content)
                rows.append({"error": reply.error, "content": None if content is None else len(contents) - 1})
            return rows

        def sync(backend: Any, params: dict[str, Any]) -> Any:
            return answered(call(backend, params))

        async def wait(backend: Any, params: dict[str, Any]) -> Any:
            return answered(await call(backend, params))

        return _Request(self, name, {name: wait if is_async else sync}), contents

    def _same(self) -> list[tuple[str, str | None]]:
        """Which routes lead to the same object as the default backend or an earlier route."""
        first: dict[BackendProtocol, str | None] = {self.default: None}
        return [(prefix, first.setdefault(backend, prefix)) for prefix, backend in self.sorted_routes]

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        def send(backend: Any, params: dict[str, Any]) -> Any:
            return backend.upload_files([(p, files[i][1]) for i, p in zip(params["indices"], params["paths"], strict=True)])

        request, _ = self._transfer("upload_files", send, is_async=False)
        rows = request.run(paths=[path for path, _ in files], same=self._same())
        return [FileUploadResponse(path=row["path"], error=row["error"]) for row in rows]

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        def send(backend: Any, params: dict[str, Any]) -> Any:
            return backend.aupload_files([(p, files[i][1]) for i, p in zip(params["indices"], params["paths"], strict=True)])

        request, _ = self._transfer("upload_files", send, is_async=True)
        rows = await request.arun(paths=[path for path, _ in files], same=self._same())
        return [FileUploadResponse(path=row["path"], error=row["error"]) for row in rows]

    @staticmethod
    def _downloaded(rows: list[dict[str, Any]], contents: list[Any]) -> list[FileDownloadResponse]:
        return [
            FileDownloadResponse(
                path=row["path"], content=None if row["content"] is None else contents[row["content"]], error=row["error"]
            )
            for row in rows
        ]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        request, contents = self._transfer("download_files", lambda b, q: b.download_files(q["paths"]), is_async=False)
        return self._downloaded(request.run(paths=paths, same=self._same()), contents)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        request, contents = self._transfer("download_files", lambda b, q: b.adownload_files(q["paths"]), is_async=True)
        return self._downloaded(await request.arun(paths=paths, same=self._same()), contents)


__getattr__ = _stubs.attribute(__name__)
