"""The only road from this package to behaviour: calls into the Blood binary.

Everything else here is declarations and marshalling. See conformance/README.md.
"""

from __future__ import annotations

import asyncio
import atexit
import builtins
import contextlib
import inspect
import json
import os
import queue
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

BINARY = Path(os.environ.get("DEEPAGENTS_BLOOD", Path(__file__).parents[3] / "deepagents"))


class NotPortedError(NotImplementedError):
    """Blood does not have this part of the SDK yet."""


_idle: queue.SimpleQueue[subprocess.Popen[bytes]] = queue.SimpleQueue()
_calls = 0
_exceptions: dict[str, type[BaseException]] = {"NotPortedError": NotPortedError}


def calls() -> int:
    """How many requests Blood has answered. The scoreboard ignores a pass that made none."""
    return _calls


def raises[E: type[BaseException]](cls: E) -> E:
    """Let Blood raise `cls` by name."""
    _exceptions[cls.__name__] = cls
    return cls


def text_encoding() -> str:
    """The encoding text-mode `subprocess` pipes decode with, which tests patch. Blood decodes command output with it."""
    return subprocess._text_encoding()  # noqa: SLF001


def _close(process: subprocess.Popen[bytes]) -> None:
    """Kill a process and wait until its output ends, which is after the guard of a command it was running is done."""
    with process:
        process.kill()
        process.stdout.read()


@atexit.register
def _shutdown() -> None:
    while True:
        try:
            process = _idle.get_nowait()
        except queue.Empty:
            return
        _close(process)


def _spawn() -> subprocess.Popen[bytes]:
    """In a session of its own, so Ctrl-C in a terminal interrupts this process and not the idle ones it keeps."""
    return subprocess.Popen([str(BINARY), "rpc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)


# Upstream's `_encodable_text` repairs what these store. Everywhere else text that UTF-8 cannot carry is refused: a
# path with a replaced character names another file.
_STORING = ("backends.state.", "backends.store.", "backends.utils.create_file_data", "backends.utils.update_file_data")


def _well_formed(text: str) -> str:
    """Join surrogate pairs and replace lone surrogates."""
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _storable(params: dict[str, Any]) -> dict[str, Any]:
    """`params` with the text about to be stored repaired. Paths, search text and files already stored stay as they are."""
    fixed = {k: _well_formed(v) if k in {"content", "new_string"} and isinstance(v, str) else v for k, v in params.items()}
    return fixed | {"arguments": _storable(fixed["arguments"])} if "arguments" in fixed else fixed


def _refuse_surrogates(value: Any) -> None:
    """Raise the `UnicodeEncodeError` of the first string in `value` that UTF-8 cannot carry."""
    match value:
        case str():
            value.encode()
        case dict():
            for key, item in value.items():
                _refuse_surrogates(key)
                _refuse_surrogates(item)
        case list() | tuple():
            for item in value:
                _refuse_surrogates(item)


def _encode(request: dict[str, Any]) -> bytes:
    try:
        return json.dumps(request, ensure_ascii=False).encode() + b"\n"
    except UnicodeEncodeError:
        if request.get("method", "").startswith(_STORING):
            request = {**request, "params": _storable(request["params"])}
        _refuse_surrogates(request)
        return json.dumps(request, ensure_ascii=False).encode() + b"\n"


class Host:
    """What Blood may call back into while it works on one request: `op` names to functions.

    An operation takes its params and `next`, the handler a wrap hook calls. Under `acall` it may be a coroutine
    function, and `next` is one. Objects JSON cannot carry stay here and cross as `{"__host__": index}`.
    """

    def __init__(self, operations: dict[str, Callable[..., Any]] | None = None) -> None:
        self.operations = operations or {}
        self._objects: list[object] = []
        self._index: dict[int, int] = {}

    def fork(self) -> Host:
        """Keep the graph's reference numbers but own all objects added during a run."""
        host = Host()
        host._objects = self._objects.copy()
        host._index = self._index.copy()
        return host

    def keep(self, value: object) -> dict[str, int]:
        """The same object always crosses as the same reference."""
        if id(value) not in self._index:
            self._index[id(value)] = len(self._objects)
            self._objects.append(value)
        return {"__host__": self._index[id(value)]}

    def kept(self, reference: dict[str, Any]) -> Any:
        return self._objects[reference["__host__"]]

    def failure(self, error: Exception) -> dict[str, Any]:
        """`is` names the classes `error` derives from, so Blood can tell what an `except` would catch."""
        cause = {**self.keep(error), "is": [base.__name__ for base in type(error).__mro__]}
        return {"error": {"type": type(error).__name__, "message": _well_formed(str(error)), "cause": cause}}


def _send(process: subprocess.Popen[bytes], frame: bytes) -> None:
    process.stdin.write(frame)
    process.stdin.flush()


class ProtocolError(RuntimeError):
    """The peer did not return an RPC frame."""


def _read(process: subprocess.Popen[bytes]) -> dict[str, Any]:
    line = process.stdout.readline()
    if not line:
        raise ProtocolError("Blood closed its output before answering")
    try:
        reply = json.loads(line)
    except ValueError as error:
        raise ProtocolError("Invalid RPC JSON") from error
    match reply:
        case {"result": _} if len(reply) == 1:
            return reply
        case {"error": {"type": str(), "message": str()}} if len(reply) == 1:
            return reply
        case {"callback": str(), "params": _} if len(reply) == 2:
            return reply
        case _:
            raise ProtocolError("Invalid RPC frame")


def _value(reply: dict[str, Any], host: Host) -> Any:
    """The result, or the exception Blood names. One that started in Python is raised as the same object."""
    if "error" not in reply:
        return reply["result"]
    error = reply["error"]
    if "__host__" in (error.get("cause") or {}):
        raise host.kept(error["cause"])
    exc = (_exceptions.get(error["type"]) or getattr(builtins, error["type"], RuntimeError))(error["message"])
    if "from" in (error.get("cause") or {}):
        raise exc from host.kept(error["cause"]["from"])
    raise exc


def _converse(process: subprocess.Popen[bytes], frame: bytes, host: Host) -> dict[str, Any]:
    """Send a frame, then serve Blood's callbacks until it answers."""

    def handler(request: Any) -> Any:
        return _value(_converse(process, _encode({"next": request}), host), host)

    _send(process, frame)
    while "callback" in (reply := _read(process)):
        try:
            answer = _encode({"result": host.operations[reply["callback"]](reply["params"], handler)})
        except ProtocolError:
            raise
        except Exception as error:  # noqa: BLE001  # Blood decides what an error in a callback means.
            answer = _encode(host.failure(error))
        _send(process, answer)
    return reply


async def _aconverse(process: subprocess.Popen[bytes], frame: bytes, host: Host) -> dict[str, Any]:
    async def handler(request: Any) -> Any:
        return _value(await _aconverse(process, _encode({"next": request}), host), host)

    await asyncio.to_thread(_send, process, frame)
    while "callback" in (reply := await asyncio.to_thread(_read, process)):
        try:
            result: Any | Awaitable[Any] = host.operations[reply["callback"]](reply["params"], handler)
            answer = _encode({"result": await result if inspect.isawaitable(result) else result})
        except ProtocolError:
            raise
        except Exception as error:  # noqa: BLE001
            answer = _encode(host.failure(error))
        await asyncio.to_thread(_send, process, answer)
    return reply


@contextlib.contextmanager
def _borrowed() -> Iterator[subprocess.Popen[bytes]]:
    """A process for one request. One that never got to answer it is out of step, so it is not used again."""
    try:
        process = _idle.get_nowait()
    except queue.Empty:
        process = _spawn()
    try:
        yield process
    except BaseException:
        _close(process)
        raise
    _idle.put(process)


def _answered(reply: dict[str, Any], host: Host) -> Any:
    global _calls
    try:
        value = _value(reply, host)
    except NotPortedError:
        raise
    except Exception:
        _calls += 1
        raise
    _calls += 1
    return value


def call(method: str, *, host: Host | None = None, **params: Any) -> Any:
    """Run one Blood function. Its failures come back as the Python exception they name."""
    host = host or Host()
    frame = _encode({"method": method, "params": params})
    with _borrowed() as process:
        reply = _converse(process, frame, host)
    return _answered(reply, host)


async def acall(method: str, *, host: Host | None = None, **params: Any) -> Any:
    """`call` for an event loop: callbacks may be coroutines."""
    host = host or Host()
    frame = _encode({"method": method, "params": params})
    with _borrowed() as process:
        reply = await _aconverse(process, frame, host)
    return _answered(reply, host)
