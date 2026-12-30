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
    """Text and None cross as they are, and a list with its text. Of anything else Blood needs only the type."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, list):
        return [item if isinstance(item, str) else None for item in value]
    return {"__type__": type(value).__name__}


def _components(namespace: Any) -> list[Any]:
    return [_portable(component) for component in namespace or ()]


def _validate_namespace(namespace: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_blood.call("backends.store.validate_namespace", namespace=_components(namespace)))


class _StoreHost(_blood.Host):
    def __init__(self, namespace: NamespaceFactory) -> None:
        super().__init__(
            {
                "store.context": lambda _, next_: self.keep(get_store()),
                "store.runtime": lambda _, next_: self.reference(get_runtime()),
                "store.namespace": lambda rt, _: self._scope(namespace(self.kept(rt) if rt is not None else None)),
                "store.get": self._get,
                "store.put": self._put,
                "store.search": self._search,
                "store.batch": self._batch,
            }
        )

    def reference(self, value: object | None) -> dict[str, int] | None:
        return self.keep(value) if value is not None else None

    def _scope(self, namespace: Any) -> dict[str, Any]:
        return {"components": _components(namespace), "exact": self.keep(namespace)}

    def _text(self, value: Any) -> Any:
        """Text, or a reference to anything UTF-8 cannot carry."""
        try:
            value.encode()
        except (AttributeError, UnicodeEncodeError):
            return self.keep(value)
        return value

    def _fields(self, value: Any) -> dict[str, Any]:
        """What Blood reads of a stored value, or its keys when it has no content."""
        content = value.get("content")
        if content is None:
            fields = {"__keys__": str(value.keys())}
        else:
            fields = {"content": _portable(content), "encoding": self._text(value.get("encoding", "utf-8"))}
            fields |= {name: _portable(value[name]) for name in ("created_at", "modified_at") if name in value}
        _blood._refuse_surrogates(fields)
        return fields

    def _row(self, item: Item) -> dict[str, Any]:
        key = str(item.key)
        try:
            row: dict[str, Any] = {"value": self._fields(item.value)}
        except Exception as error:  # noqa: BLE001  # Blood raises it if the operation needs this value.
            row = {"broken": self.failure(error)["error"]}
        try:
            key.encode()
        except UnicodeEncodeError as error:
            return row | {"key": key[: error.start], "exact": self.keep(key)}
        return row | {"key": key}

    def restored(self, file: dict[str, Any]) -> dict[str, Any]:
        """`file` with the encoding `_text` kept."""
        encoding = file["encoding"]
        return file if isinstance(encoding, str) else file | {"encoding": self.kept(encoding)}

    def _found(self, item: Item | None) -> Any:
        return self._fields(item.value) if item is not None else None

    def _page(self, items: list[Item] | None) -> list[dict[str, Any]]:
        return [self._row(item) for item in items or ()]

    def _ops(self, p: dict[str, Any]) -> list[PutOp]:
        namespace = self.kept(p["namespace"])
        return [PutOp(namespace, key if isinstance(key, str) else self.kept(key), p["value"]) for key in p["keys"]]

    def _get(self, p, _):
        return self._found(self.kept(p["store"]).get(self.kept(p["namespace"]), p["key"]))

    def _put(self, p, _):
        self.kept(p["store"]).put(self.kept(p["namespace"]), p["key"], self.restored(p["value"]))

    def _search(self, p, _):
        store = self.kept(p.pop("store"))
        return self._page(store.search(self.kept(p.pop("namespace")), **p))

    def _batch(self, p, _):
        self.kept(p["store"]).batch(self._ops(p))


class _AsyncStoreHost(_StoreHost):
    async def _get(self, p, _):
        return self._found(await self.kept(p["store"]).aget(self.kept(p["namespace"]), p["key"]))

    async def _put(self, p, _):
        await self.kept(p["store"]).aput(self.kept(p["namespace"]), p["key"], self.restored(p["value"]))

    async def _search(self, p, _):
        store = self.kept(p.pop("store"))
        return self._page(await store.asearch(self.kept(p.pop("namespace")), **p))

    async def _batch(self, p, _):
        await self.kept(p["store"]).abatch(self._ops(p))


def _read_result(host: _StoreHost, reply: dict[str, Any]) -> ReadResult:
    file = reply["file_data"]
    return ReadResult(**reply | {"file_data": host.restored(file) if file is not None else None})


class StoreBackend(BackendProtocol):
    def __init__(self, *, namespace: NamespaceFactory, store: BaseStore | None = None) -> None:
        self._namespace = namespace
        self._store = store

    def _call(self, name: str, **arguments: Any) -> Any:
        return self._ask(_StoreHost(self._namespace), name, **arguments)

    def _ask(self, host: _StoreHost, name: str, **arguments: Any) -> Any:
        return _blood.call(f"backends.store.{name}", host=host, store=host.reference(self._store), **arguments)

    async def _acall(self, name: str, **arguments: Any) -> Any:
        return await self._aask(_AsyncStoreHost(self._namespace), name, **arguments)

    async def _aask(self, host: _StoreHost, name: str, **arguments: Any) -> Any:
        return await _blood.acall(f"backends.store.{name}", host=host, store=host.reference(self._store), **arguments)

    def ls(self, path: str) -> LsResult:
        return LsResult(**self._call("ls", path=path))

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        host = _StoreHost(self._namespace)
        return _read_result(host, self._ask(host, "read", file_path=file_path, offset=offset, limit=limit))

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        host = _AsyncStoreHost(self._namespace)
        return _read_result(host, await self._aask(host, "read", file_path=file_path, offset=offset, limit=limit))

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
