"""`deepagents.backends.context_hub`, with host references for the LangSmith client.

The cache and the batch queue live in Blood, in one request that stays open for as long as the backend does. Calls go
into a queue Blood reads from, and each waits for Blood's reply to it.
"""

from __future__ import annotations

import logging
import queue
import threading
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langsmith import Client
from langsmith.schemas import FileEntry
from langsmith.utils import LangSmithConflictError, LangSmithError, LangSmithNotFoundError

from deepagents import _blood, _stubs
from deepagents.backends.protocol import (
    FILE_NOT_FOUND,  # noqa: F401
    INVALID_PATH,  # noqa: F401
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

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


class _Carried(Exception):
    """An exception of the client's that must not cross as it is, carried through Blood to each caller it fails.

    A `KeyboardInterrupt` or `SystemExit` would end the open request while another of its callbacks waits.
    """

    def __init__(self, raised: BaseException) -> None:
        super().__init__()
        self.raised = raised


def _carried(
    callback: Callable[[Any, Any], Any], handled: tuple[type[Exception], ...] = ()
) -> Callable[[Any, Any], Any]:
    def run(params: Any, next_: Any) -> Any:
        try:
            return callback(params, next_)
        except Exception as raised:
            # Upstream prints such an error into the result, so what printing it raises reaches the caller instead.
            # The `handled` ones it deals with unprinted.
            if isinstance(raised, LangSmithError) and not isinstance(raised, handled):
                try:
                    str(raised)
                except BaseException as unprintable:  # noqa: BLE001
                    raise _Carried(unprintable) from None
            raise
        except BaseException as raised:
            raise _Carried(raised) from None

    return run


@dataclass
class _Held:
    error: object
    under_way: set[int]
    """The calls that were under way when it was raised, one of which is still making it take effect."""
    last: int | None = None
    """The last call made before all of those were over. No later one can be failed by this error."""


class _SessionHost(_blood.Host):
    """A `Host` that lets go of what it keeps. A session lives as long as its backend, and only errors are kept here.

    An error fails the calls queued until it has taken effect, which is over once the calls under way when it was
    raised are. It is dropped when those queued until then are over too.
    """

    def __init__(self, operations: dict[str, Callable[..., Any]], under_way: Callable[[], set[int]]) -> None:
        super().__init__(operations)
        self._under_way = under_way
        self._errors: dict[int, _Held] = {}
        self._count = 0

    def keep(self, value: object) -> dict[str, int]:
        under_way = self._under_way()
        with self._lock:
            self._count += 1
            self._errors[self._count] = _Held(value, under_way)
            return {"__host__": self._count}

    def kept(self, reference: dict[str, Any]) -> Any:
        return self._errors[reference["__host__"]].error

    def release(self, under_way: set[int], newest: int) -> None:
        """A call is over: `under_way` are the ones that are not, and `newest` is the last one made."""
        oldest = min(under_way, default=newest + 1)
        with self._lock:
            for key, held in list(self._errors.items()):
                if held.last is None:
                    held.under_way &= under_way
                    if not held.under_way:
                        held.last = newest
                if held.last is not None and oldest > held.last:
                    del self._errors[key]


class _Session:
    """One open `serve` request. It holds no reference to the backend, so that dropping the backend ends it."""

    def __init__(self, identifier: str, client: Any) -> None:
        self._identifier = identifier
        self._client = client
        self._jobs: queue.SimpleQueue[dict | None] = queue.SimpleQueue()
        self._waiting: dict[int, queue.SimpleQueue[Any]] = {}
        self._lock = threading.Lock()
        self._ended: BaseException | None = None
        self._active: set[int] = set()
        self._abandoned: set[int] = set()
        self._asked = 0
        operations = {
            "hub.accept": lambda _, next_: self._jobs.get(),
            "hub.pull": _carried(self._pull, (LangSmithNotFoundError,)),
            "hub.push": _carried(self._push, (LangSmithConflictError,)),
            "hub.reply": self._reply,
            "hub.exception": _carried(self._exception),
            "hub.warning": _carried(lambda message, _: logger.warning("%s", message)),
        }
        # The host asks for the calls under way without holding a reference back to this object.
        active, lock = self._active, self._lock

        def under_way() -> set[int]:
            with lock:
                return set(active)

        self._host = _SessionHost(operations, under_way)
        threading.Thread(target=self._serve, name="context-hub-session", daemon=True).start()

    def _serve(self) -> None:
        try:
            _blood.call("backends.context_hub.serve", host=self._host, identifier=self._identifier)
            error: BaseException = _blood.ProtocolError("The Context Hub session is over")
        except BaseException as raised:  # noqa: BLE001  # Raised again in each waiting caller.
            error = raised
        with self._lock:
            self._ended = error
            for reply in self._waiting.values():
                reply.put(error)

    def _pull(self, _: Any, next_: Any) -> dict[str, Any]:
        context = self._client.pull_agent(self._identifier)
        entries = [
            {"path": path, "content": entry.content} if isinstance(entry, FileEntry) else {"path": path, "repo_handle": entry.repo_handle}
            for path, entry in context.files.items()
        ]
        return {"commit_hash": context.commit_hash, "entries": entries}

    def _push(self, request: dict[str, Any], _: Any) -> Any:
        files = {
            file["path"]: FileEntry(type="file", content=file["content"]) if file["content"] is not None else None
            for file in request["files"]
        }
        return self._client.push_agent(self._identifier, files=files, parent_commit=request["parent_commit"])

    def _exception(self, record: dict[str, Any], _: Any) -> None:
        error = record["error"]
        raised = self._host.kept(error) if error and "__host__" in error else None
        logger.error("%s", record["message"], exc_info=raised)

    def _reply(self, frame: dict[str, Any], _: Any) -> None:
        with self._lock:
            number = frame["id"]
            self._waiting.pop(number).put(frame)
            if number in self._abandoned:
                self._abandoned.remove(number)
                self._over(number)

    def _over(self, number: int) -> None:
        self._active.discard(number)
        self._host.release(self._active, self._asked)

    def ask(self, op: str, **params: Any) -> Any:
        # Text to store is repaired, which is what upstream's reads show of it. Refused here, where the caller is.
        params = _blood._storable(params)  # noqa: SLF001
        _blood._refuse_surrogates(params)  # noqa: SLF001
        reply: queue.SimpleQueue[Any] = queue.SimpleQueue()
        with self._lock:
            if self._ended is not None:
                raise self._ended
            self._asked += 1
            number = self._asked
            self._waiting[number] = reply
            self._active.add(number)
            self._jobs.put({"id": number, "op": op, "params": params})
        try:
            frame = reply.get()
            if isinstance(frame, BaseException):
                raise frame
            return _blood._answered(frame, self._host)  # noqa: SLF001
        except _Carried as carried:
            raise carried.raised  # noqa: B904
        finally:
            with self._lock:
                # A caller that was interrupted leaves its call under way in Blood until the reply comes.
                if number in self._waiting and self._ended is None:
                    self._abandoned.add(number)
                else:
                    self._over(number)

    @property
    def ended(self) -> bool:
        return self._ended is not None

    def close(self) -> None:
        self._jobs.put(None)


class ContextHubBackend(BackendProtocol):
    def __init__(self, identifier: str, *, client: Client | None = None) -> None:
        self._identifier = identifier
        self._client = client if client is not None else Client()
        self._opened: _Session | None = None
        self._opening = threading.Lock()

    def _ask(self, op: str, **params: Any) -> Any:
        with self._opening:
            if self._opened is None or self._opened.ended:
                self._opened = _Session(self._identifier, self._client)
                weakref.finalize(self, self._opened.close)
        return self._opened.ask(op, **params)

    def get_linked_entries(self) -> dict[str, str]:
        return self._ask("get_linked_entries")

    def has_prior_commits(self) -> bool:
        return self._ask("has_prior_commits")

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return ReadResult(**self._ask("read", file_path=file_path, offset=offset, limit=limit))

    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(**self._ask("write", file_path=file_path, content=content))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        return EditResult(
            **self._ask("edit", file_path=file_path, old_string=old_string, new_string=new_string, replace_all=replace_all)
        )

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(**self._ask("delete", file_path=file_path))

    def ls(self, path: str = "/") -> LsResult:
        return LsResult(**self._ask("ls", path=path))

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
            **self._ask("grep", pattern=pattern, path=path, glob=glob, max_count=max_count, ignore_case=ignore_case)
        )

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(**self._ask("glob", pattern=pattern, path=path))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(**reply) for reply in self._ask("upload_files", files=_encode_files(files))]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return _decode_files(self._ask("download_files", paths=paths))


__getattr__ = _stubs.attribute(__name__)
