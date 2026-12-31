"""`deepagents.backends.store`, with host references for the runtime and BaseStore."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.config import get_store
from langgraph.runtime import Runtime, get_runtime
from langgraph.store.base import BaseStore, Item, PutOp

from deepagents import _blood, _stubs
from deepagents.backends.protocol import (
    BackendProtocol,
    DeleteResult,
    EditResult,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
    _decode_files,
    _encode_files,
)

NamespaceFactory = Callable[[Runtime[Any]], tuple[str, ...]]


def _portable(value: Any) -> Any:
    """Text, lists and None cross as they are. Blood needs only the type of anything else, which JSON may not carry."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, list):
        return [_portable(item) for item in value]
    return {"__type__": type(value).__name__}


def _components(namespace: Any) -> list[Any]:
    return [_portable(component) for component in namespace or ()]


def _validate_namespace(namespace: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_blood.call("backends.store.validate_namespace", namespace=_components(namespace)))


def _value(item: Item | None) -> Any:
    return {key: _portable(field) for key, field in item.value.items()} if item is not None else None


def _page(items: list[Item]) -> list[dict[str, Any]]:
    return [{"key": item.key, "value": _value(item)} for item in items]


def _ops(p: dict[str, Any]) -> list[PutOp]:
    return [PutOp(tuple(p["namespace"]), key, p["value"]) for key in p["keys"]]


class _StoreHost(_blood.Host):
    def __init__(self, namespace: NamespaceFactory) -> None:
        super().__init__(
            {
                "store.context": lambda _, next_: self.keep(get_store()),
                "store.runtime": lambda _, next_: self.reference(get_runtime()),
                "store.namespace": lambda rt, _: _components(namespace(self.kept(rt) if rt is not None else None)),
                "store.get": self._get,
                "store.put": self._put,
                "store.search": self._search,
                "store.batch": self._batch,
            }
        )

    def reference(self, value: object | None) -> dict[str, int] | None:
        return self.keep(value) if value is not None else None

    def _get(self, p, _):
        return _value(self.kept(p["store"]).get(tuple(p["namespace"]), p["key"]))

    def _put(self, p, _):
        self.kept(p["store"]).put(tuple(p["namespace"]), p["key"], p["value"])

    def _search(self, p, _):
        store = self.kept(p.pop("store"))
        return _page(store.search(tuple(p.pop("namespace")), **p))

    def _batch(self, p, _):
        self.kept(p["store"]).batch(_ops(p))


class _AsyncStoreHost(_StoreHost):
    async def _get(self, p, _):
        return _value(await self.kept(p["store"]).aget(tuple(p["namespace"]), p["key"]))

    async def _put(self, p, _):
        await self.kept(p["store"]).aput(tuple(p["namespace"]), p["key"], p["value"])

    async def _search(self, p, _):
        store = self.kept(p.pop("store"))
        return _page(await store.asearch(tuple(p.pop("namespace")), **p))

    async def _batch(self, p, _):
        await self.kept(p["store"]).abatch(_ops(p))


class StoreBackend(BackendProtocol):
    def __init__(self, *, namespace: NamespaceFactory, store: BaseStore | None = None) -> None:
        self._namespace = namespace
        self._store = store

    def _call(self, name: str, **arguments: Any) -> Any:
        host = _StoreHost(self._namespace)
        return _blood.call(f"backends.store.{name}", host=host, store=host.reference(self._store), **arguments)

    async def _acall(self, name: str, **arguments: Any) -> Any:
        host = _AsyncStoreHost(self._namespace)
        return await _blood.acall(f"backends.store.{name}", host=host, store=host.reference(self._store), **arguments)

    def ls(self, path: str) -> LsResult:
        return LsResult(**self._call("ls", path=path))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**self._call("read", file_path=file_path, offset=offset, limit=limit))

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**await self._acall("read", file_path=file_path, offset=offset, limit=limit))

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**self._call("write", file_path=file_path, content=content))

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**await self._acall("write", file_path=file_path, content=content))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(
            **self._call("edit", file_path=file_path, old_string=old_string, new_string=new_string, replace_all=replace_all)
        )

    async def aedit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(
            **await self._acall("edit", file_path=file_path, old_string=old_string, new_string=new_string, replace_all=replace_all)
        )

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(**self._call("delete", file_path=file_path))

    async def adelete(self, file_path: str) -> DeleteResult:
        return DeleteResult(**await self._acall("delete", file_path=file_path))

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        ignore_case: bool = False,
    ) -> GrepResult:
        return GrepResult(
            **self._call("grep", pattern=pattern, path=path, glob=glob, max_count=max_count, ignore_case=ignore_case)
        )

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**self._call("glob", pattern=pattern, path=path))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(**reply) for reply in self._call("upload_files", files=_encode_files(files))]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return _decode_files(self._call("download_files", paths=paths))


__getattr__ = _stubs.attribute(__name__)
