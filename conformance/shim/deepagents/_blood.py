"""The only road from this package to behaviour: calls into the Blood binary.

Everything else here is declarations and marshalling. See conformance/README.md.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import builtins
import contextlib
import contextvars
import inspect
import json
import os
import queue
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

_E = TypeVar("_E", bound="type[BaseException]")

# A wheel carries the binary beside this file; the source tree has it at the repository root.
_BUNDLED = Path(__file__).parent / "_bin" / "deepagents"
BINARY = _BUNDLED if _BUNDLED.is_file() else Path(os.environ.get("DEEPAGENTS_BLOOD", Path(__file__).parents[3] / "deepagents"))


class NotPortedError(NotImplementedError):
    """Blood does not have this part of the SDK yet."""


# A run holds a process for as long as it lasts, so many subagents at once need many. No more than these outlive them.
KEPT_PROCESSES = 8
_idle_turn = threading.Lock()
_idle: queue.SimpleQueue[subprocess.Popen[bytes]] = queue.SimpleQueue()
_calls = 0
_exceptions: dict[str, type[BaseException]] = {"NotPortedError": NotPortedError}


def calls() -> int:
    """How many requests Blood has answered. The scoreboard ignores a pass that made none."""
    return _calls


def raises(cls: _E) -> _E:
    """Let Blood raise `cls` by name."""
    _exceptions[cls.__name__] = cls
    return cls


_leaving_conversation: set[Callable[..., Any]] = set()


def leaves_conversation[F: Callable[..., Any]](method: F) -> F:
    """A model wrapper's method that reads neither the request's messages nor the state, and passes them on."""
    _leaving_conversation.add(method)
    return method


def leaves_conversation_alone(owner: object, *names: str) -> bool:
    """Whether every method of `owner` in `names` is still one marked so: a test or a subclass may have replaced it."""
    return all(getattr(getattr(owner, name, None), "__func__", None) in _leaving_conversation for name in names)


def text_encoding() -> str:
    """The encoding text-mode `subprocess` pipes decode with, which tests patch. Blood decodes command output with it."""
    return subprocess._text_encoding()  # noqa: SLF001


def _close(process: subprocess.Popen[bytes]) -> None:
    """Kill a process and wait until its output ends, which is after the guard of a command it was running is done."""
    with process:
        process.kill()
        process.stdout.read()
        with contextlib.suppress(OSError):  # What was still buffered for a process that is gone.
            process.stdin.close()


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


def _deeply_well_formed(value: Any) -> Any:
    match value:
        case str():
            return _well_formed(value)
        case dict():
            return {key: _deeply_well_formed(item) for key, item in value.items()}
        case list() | tuple():
            return [_deeply_well_formed(item) for item in value]
    return value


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
        elif request.get("method", "").startswith("middleware.summarization."):
            # Upstream summarizes such a history. Blood reads it repaired; the client keeps its own messages.
            request = _deeply_well_formed(request)
        _refuse_surrogates(request)
        return json.dumps(request, ensure_ascii=False).encode() + b"\n"


def _printed(describe: Callable[[object], str], error: BaseException) -> str:
    """`describe(error)`. An exception that cannot describe itself still has to reach Blood, or its caller waits."""
    try:
        return describe(error)
    except BaseException:  # noqa: BLE001
        return f"<unprintable {type(error).__name__}>"


def _read_off(error: Exception, name: str, default: Any = None) -> Any:
    """An attribute of `error`. A property that fails must not keep the failure from reaching Blood."""
    try:
        return getattr(error, name, default)
    except BaseException:  # noqa: BLE001
        return default


class Host:
    """What Blood may call back into while it works on one request: `op` names to functions.

    An operation takes its params and `next`, the handler a wrap hook calls. Under `acall` it may be a coroutine
    function, and `next` is one. Objects JSON cannot carry stay here and cross as `{"__host__": index}`.
    """

    def __init__(self, operations: dict[str, Callable[..., Any]] | None = None) -> None:
        self.operations = operations or {}
        self._objects: list[object] = []
        self._index: dict[int, int] = {}
        self._lock = threading.Lock()
        # The messages Blood announced, in order. See src/rpc/kept.blood.
        self.messages: list[dict[str, Any]] = []
        self.tool_sets: list[list[dict[str, Any]]] = []
        # Gets a run's events. See src/rpc/events.blood.
        self.listener: Callable[[dict[str, Any]], None] | None = None

    def tell(self, event: dict[str, Any]) -> None:
        """Tell Blood what happens inside the callback this is called from. Nothing answers it."""
        for host, connection, lane in reversed(_answering.get()):
            if host is self:
                connection.tell(lane, event)
                return

    def fork(self) -> Host:
        """Keep the graph's reference numbers but own all objects added during a run."""
        host = Host()
        with self._lock:
            host._objects = self._objects.copy()
            host._index = self._index.copy()
        return host

    def keep(self, value: object) -> dict[str, int]:
        """The same object always crosses as the same reference."""
        with self._lock:
            if id(value) not in self._index:
                self._index[id(value)] = len(self._objects)
                self._objects.append(value)
            return {"__host__": self._index[id(value)]}

    def kept(self, reference: dict[str, Any]) -> Any:
        return self._objects[reference["__host__"]]

    def failure(self, error: Exception) -> dict[str, Any]:
        """`is` names the classes `error` derives from, so Blood can tell what an `except` would catch."""
        described = _well_formed(_printed(repr, error))
        cause = {**self.keep(error), "is": [base.__name__ for base in type(error).__mro__], "repr": described, **_read_off(error, "blood_cause", {})}
        status = _read_off(error, "status_code")
        if isinstance(status, int):
            cause["status_code"] = status
        if _read_off(error, "is_retryable") is False:
            cause["no_retry"] = True
        return {"error": {"type": type(error).__name__, "message": _well_formed(_printed(str, error)), "cause": cause}}


# The callbacks the current code runs in, outermost first: the host, its connection and the lane.
_answering: contextvars.ContextVar[tuple[tuple[Host, Any, Any], ...]] = contextvars.ContextVar("answering", default=())


class ProtocolError(RuntimeError):
    """The peer did not return an RPC frame."""


def _send(process: subprocess.Popen[bytes], frame: bytes) -> None:
    try:
        process.stdin.write(frame)
        process.stdin.flush()
    except (OSError, ValueError) as error:
        raise ProtocolError("Blood closed its input") from error


def _read(process: subprocess.Popen[bytes]) -> dict[str, Any]:
    line = process.stdout.readline()
    if not line:
        raise ProtocolError("Blood closed its output before answering")
    try:
        reply = json.loads(line)
    except ValueError as error:
        raise ProtocolError("Invalid RPC JSON") from error
    if isinstance(reply, dict) and len(reply) == 1 and isinstance(reply.get("stream"), dict):
        return reply
    match reply:
        case {"result": _, **rest} if not rest.keys() - {"lane"}:
            return reply
        case {"error": {"type": str(), "message": str()}, **rest} if not rest.keys() - {"lane"}:
            return reply
        case {"callback": str(), "params": _, **rest} if not rest.keys() - {"lane"}:
            return reply
        case {"cancel": int()} | {"keep": list()} | {"keep_tools": list()} | {"stream": dict()} if len(reply) == 1:
            return reply
        case _:
            raise ProtocolError("Invalid RPC frame")


def _value(reply: dict[str, Any], host: Host) -> Any:
    """The result, or the exception Blood names. One that started in Python is raised as the same object."""
    if "error" not in reply:
        return reply["result"]
    error = reply["error"]
    cause = error.get("cause") or {}
    if "__host__" in cause:
        raise host.kept(cause)
    cls = _exceptions.get(error["type"]) or getattr(builtins, error["type"], RuntimeError)
    if error["type"] == "ModelRefusalError" and isinstance(cause, dict) and cause.get("raw_message") is not None:
        from deepagents import _agent as agent_module  # noqa: PLC0415  # Avoids importing model classes until a refusal is raised.

        exc = cls(error["message"], raw_message=agent_module.Wire(host).load(cause["raw_message"]))
    elif error["type"] in ("StructuredOutputValidationError", "MultipleStructuredOutputsError") and "ai_message" in cause:
        from deepagents import _agent as agent_module  # noqa: PLC0415

        reply_message = agent_module.Wire(host).load(cause["ai_message"])
        if error["type"] == "MultipleStructuredOutputsError":
            exc = cls(cause["tool_names"], reply_message)
        else:
            exc = cls(cause["tool_names"][0], ValueError(cause["source"]), reply_message)
    elif error["type"] == "UnicodeDecodeError" and isinstance(cause, dict) and cause.get("unicode_decode_error") is not None:
        details = cause["unicode_decode_error"]
        exc = UnicodeDecodeError(
            details["encoding"],
            base64.b64decode(details["object"]),
            details["start"],
            details["end"],
            details["reason"],
        )
    else:
        exc = cls(error["message"])
    if isinstance(cause, dict) and "interrupts" in cause:
        from deepagents import _agent as agent_module  # noqa: PLC0415  # As above.

        exc = cls(agent_module.Wire(host).interrupts(cause["interrupts"]))
    if error["type"] == "ParentCommand" and isinstance(cause, dict) and "command" in cause:
        exc = cls(replace(host.kept(cause["command"]), graph=cause["graph"]))
    if "from" in cause:
        raise exc from host.kept(cause["from"])
    raise exc


def exception(error: dict[str, Any], host: Host) -> BaseException:
    """The exception a frame's `error` names."""
    try:
        return _value({"error": error}, host)
    except Exception as raised:  # noqa: BLE001
        return raised


class _Lane:
    """One of the callbacks Blood runs at the same time, in a thread of its own, with the callbacks nested in it.

    Lane 0 is the caller's own thread. Only that one reads the pipe; it sorts the other lanes' frames into `inbox`.
    """

    def __init__(self, connection: _Connection, number: int, first: dict[str, Any]) -> None:
        self.connection = connection
        self.number = number
        self.inbox: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        self.thread = threading.Thread(target=contextvars.copy_context().run, args=(self.run, first), daemon=True)

    def run(self, first: dict[str, Any]) -> None:
        try:
            self.connection.answer(first, self)
        except BaseException as error:  # noqa: BLE001  # Raised again in the caller's thread.
            self.connection.abort(error)

    def encode(self, frame: dict[str, Any]) -> bytes:
        return _encode({**frame, "lane": self.number})

    def send(self, frame: bytes) -> None:
        self.connection.send(frame)

    def receive(self) -> dict[str, Any]:
        reply = self.inbox.get()
        if reply is None:
            raise ProtocolError("The connection to Blood is gone")
        return reply


class _Connection:
    """One request: its frames, and the host's callbacks that answer Blood's."""

    def __init__(self, process: subprocess.Popen[bytes], host: Host) -> None:
        self.process = process
        self.host = host
        self.lanes: dict[int, _Lane] = {}
        self.turn = threading.Lock()
        self.broken: BaseException | None = None
        # With a listener a thread of its own reads the pipe, so that events do not wait for lane 0's callbacks.
        self.inbox: queue.SimpleQueue[dict[str, Any] | ProtocolError] | None = None
        self.awaited = 1
        if host.listener is not None:
            self.inbox = queue.SimpleQueue()
            self.pump = threading.Thread(target=contextvars.copy_context().run, args=(self.read_on,), daemon=True)

    encode = staticmethod(_encode)

    def send(self, frame: bytes) -> None:
        with self.turn:
            _send(self.process, frame)

    def tell(self, lane: _Lane | _Connection, event: dict[str, Any]) -> None:
        lane.send(lane.encode({"event": event}))

    def read_on(self) -> None:
        """Read until lane 0 has every answer it waits for: what comes after belongs to the process's next request."""
        while self.awaited:
            try:
                reply = self.next_frame()
            except BaseException as error:  # noqa: BLE001  # Raised again where lane 0 waits.
                self.inbox.put(error)
                return
            self.awaited -= "callback" not in reply
            self.inbox.put(reply)

    def receive(self) -> dict[str, Any]:
        if self.inbox is None:
            return self.next_frame()
        reply = self.inbox.get()
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def next_frame(self) -> dict[str, Any]:
        """The next frame for lane 0."""
        while True:
            try:
                reply = _read(self.process)
            except ProtocolError:
                if self.broken is not None:
                    raise self.broken from None
                raise
            if "keep" in reply:
                self.host.messages += reply["keep"]
                continue
            if "keep_tools" in reply:
                self.host.tool_sets.append(reply["keep_tools"])
                continue
            if "stream" in reply:
                self.host.listener(reply["stream"])
                continue
            number = reply.get("lane", 0)
            if number == 0:
                return reply
            if number in self.lanes:
                self.lanes[number].inbox.put(reply)
            else:
                # A request that stays open, such as a Context Hub session, would otherwise keep a lane for every call.
                self.lanes = {n: lane for n, lane in self.lanes.items() if lane.thread.is_alive()}
                self.lanes[number] = _Lane(self, number, reply)
                self.lanes[number].thread.start()

    def converse(self, frame: bytes, lane: _Lane | _Connection) -> dict[str, Any]:
        """Send a frame, then serve Blood's callbacks until it answers."""
        lane.send(frame)
        while "callback" in (reply := lane.receive()):
            self.answer(reply, lane)
        return reply

    def answer(self, call: dict[str, Any], lane: _Lane | _Connection) -> None:
        def handler(request: Any) -> Any:
            self.awaited += lane is self
            return _value(self.converse(lane.encode({"next": request}), lane), self.host)

        token = _answering.set((*_answering.get(), (self.host, self, lane)))
        try:
            frame = lane.encode({"result": self.host.operations[call["callback"]](call["params"], handler)})
        except ProtocolError:
            raise
        except Exception as error:  # noqa: BLE001  # Blood decides what an error in a callback means.
            frame = lane.encode(self.host.failure(error))
        finally:
            _answering.reset(token)
        lane.send(frame)

    def abort(self, error: BaseException) -> None:
        self.broken = self.broken or error
        self.process.kill()

    def close(self, *, wait: bool) -> None:
        """Stop the lanes. A thread cannot be stopped, so without `wait` one still in a tool is left to finish."""
        for lane in self.lanes.values():
            lane.inbox.put(None)
        if wait:
            for lane in self.lanes.values():
                lane.thread.join()


def _unraisable(error: BaseException) -> BaseException:
    """What a coroutine that awaits a function raising `error` ends with: Python takes a `GeneratorExit` for its own end."""
    return RuntimeError("coroutine ignored GeneratorExit") if isinstance(error, GeneratorExit) else error


class _AsyncLane:
    """`_Lane` for an event loop: a task instead of a thread, which Blood may cancel."""

    def __init__(self, connection: _AsyncConnection, number: int) -> None:
        self.connection = connection
        self.number = number
        self.inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.cancelled = False
        self.task = asyncio.ensure_future(self.run())

    async def run(self) -> None:
        try:
            await self.connection.answer(await self.receive(), self)
        except BaseException as error:  # noqa: BLE001  # Raised again in the caller's task.
            if not self.cancelled:
                self.connection.abort(_unraisable(error))

    def cancel(self) -> None:
        self.cancelled = True
        self.task.cancel()

    def encode(self, frame: dict[str, Any]) -> bytes:
        return _encode({**frame, "lane": self.number})

    async def send(self, frame: bytes) -> None:
        if not self.cancelled:
            await self.connection.send(frame)

    async def receive(self) -> dict[str, Any]:
        if self.cancelled:
            raise asyncio.CancelledError
        return await self.inbox.get()


class _AsyncConnection:
    """`_Connection` for an event loop, where a callback may be a coroutine."""

    def __init__(self, process: subprocess.Popen[bytes], host: Host) -> None:
        self.process = process
        self.host = host
        self.lanes: dict[int, _AsyncLane] = {}
        # Not the loop's own executor: a test's sync tools run there and may fill it while they wait for each other.
        self.reader = ThreadPoolExecutor(1)
        self.writer = ThreadPoolExecutor(1)
        self.broken: BaseException | None = None
        self.answering = 0
        self.died = False
        self.turn = threading.Lock()
        self.told: list[bytes] = []
        self.loop = asyncio.get_running_loop()
        # As in `_Connection`.
        self.inbox: asyncio.Queue[dict[str, Any] | BaseException] | None = None
        self.awaited = 1
        if host.listener is not None:
            self.inbox = asyncio.Queue()

    encode = staticmethod(_encode)

    async def send(self, frame: bytes) -> None:
        await asyncio.get_running_loop().run_in_executor(self.writer, _send, self.process, frame)

    def tell(self, lane: _AsyncLane | _AsyncConnection, event: dict[str, Any]) -> None:
        """From any thread, and in order with what is sent before and after."""
        frame = lane.encode({"event": event})
        with self.turn:
            self.told.append(frame)
            if len(self.told) > 1:
                return
        with contextlib.suppress(RuntimeError):  # The run is over.
            self.writer.submit(self.send_told)

    def send_told(self) -> None:
        """Write all that was told since the last time at once."""
        with self.turn:
            frames, self.told = self.told, []
        with contextlib.suppress(ProtocolError):  # The reading side finds out as well.
            _send(self.process, b"".join(frames))

    def read_on(self) -> None:
        """`_Connection.read_on`, which leaves to the event loop all but the events themselves."""
        with contextlib.suppress(RuntimeError):  # The loop is closed.
            while self.awaited:
                try:
                    reply = self.taken(_read(self.process))
                except BaseException as error:  # noqa: BLE001  # Raised again where lane 0 waits.
                    self.loop.call_soon_threadsafe(self.inbox.put_nowait, self.broken or error)
                    return
                if reply is None:
                    continue
                self.awaited -= "callback" not in reply and "cancel" not in reply and not reply.get("lane", 0)
                self.loop.call_soon_threadsafe(self.pass_on, reply)

    def pass_on(self, reply: dict[str, Any]) -> None:
        if (own := self.sorted(reply)) is not None:
            self.inbox.put_nowait(own)

    async def receive(self) -> dict[str, Any]:
        if self.inbox is None:
            return await self.next_frame()
        reply = await self.inbox.get()
        if isinstance(reply, BaseException):
            raise reply
        return reply

    async def next_frame(self) -> dict[str, Any]:
        while True:
            try:
                reply = await asyncio.get_running_loop().run_in_executor(self.reader, _read, self.process)
            except ProtocolError:
                if self.broken is not None:
                    raise self.broken from None
                raise
            if (taken := self.taken(reply)) is not None and (own := self.sorted(taken)) is not None:
                return own

    def taken(self, reply: dict[str, Any]) -> dict[str, Any] | None:
        """A frame that is for a lane. The others are dealt with here, off the event loop when a thread reads."""
        if "stream" in reply:
            self.host.listener(reply["stream"])
        elif "keep" in reply:
            self.host.messages += reply["keep"]
        elif "keep_tools" in reply:
            self.host.tool_sets.append(reply["keep_tools"])
        else:
            return reply
        return None

    def sorted(self, reply: dict[str, Any]) -> dict[str, Any] | None:
        """A frame for lane 0. The other lanes get theirs here."""
        if "cancel" in reply:
            if reply["cancel"] in self.lanes:
                self.lanes[reply["cancel"]].cancel()
            return None
        number = reply.get("lane", 0)
        if number == 0:
            return reply
        if number not in self.lanes:
            self.lanes[number] = _AsyncLane(self, number)
        self.lanes[number].inbox.put_nowait(reply)
        return None

    async def converse(self, frame: bytes, lane: _AsyncLane | _AsyncConnection) -> dict[str, Any]:
        await lane.send(frame)
        while "callback" in (reply := await lane.receive()):
            await self.answer(reply, lane)
        return reply

    async def answer(self, call: dict[str, Any], lane: _AsyncLane | _AsyncConnection) -> None:
        async def handler(request: Any) -> Any:
            self.awaited += lane is self
            return _value(await self.converse(lane.encode({"next": request}), lane), self.host)

        own = lane is self
        self.answering += own
        token = _answering.set((*_answering.get(), (self.host, self, lane)))
        try:
            result: Any | Awaitable[Any] = self.host.operations[call["callback"]](call["params"], handler)
            frame = lane.encode({"result": await result if inspect.isawaitable(result) else result})
        except ProtocolError:
            raise
        except Exception as error:  # noqa: BLE001
            frame = lane.encode(self.host.failure(error))
        finally:
            self.answering -= own
            _answering.reset(token)
        await lane.send(frame)

    async def watch(self, caller: asyncio.Task[Any]) -> None:
        """Cancel the caller if Blood dies while it awaits a callback of its own, when nothing reads the pipe."""
        while not (self.answering and self.process.poll() is not None):
            await asyncio.sleep(0.05)
        self.died = True
        caller.cancel()

    def abort(self, error: BaseException) -> None:
        self.broken = self.broken or error
        self.process.kill()

    async def close(self) -> None:
        """Wait for the lanes. Like LangGraph's executor, cancel again what still cleans up after the first time."""
        tasks = [lane.task for lane in self.lanes.values()]
        for lane in self.lanes.values():
            lane.cancel()
        self.reader.shutdown(wait=False)
        try:
            if tasks:
                await asyncio.wait(tasks)
        finally:
            self.writer.shutdown(wait=False)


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
    with _idle_turn:
        spare = _idle.qsize() >= KEPT_PROCESSES
        if not spare:
            _idle.put(process)
    if spare:
        _close(process)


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
        connection = _Connection(process, host)
        wait = True
        if connection.inbox is not None:
            connection.pump.start()
        try:
            reply = connection.converse(frame, connection)
        except BaseException as error:
            process.kill()
            wait = not isinstance(error, ProtocolError)
            raise
        finally:
            connection.close(wait=wait)
    return _answered(reply, host)


async def acall(method: str, *, host: Host | None = None, **params: Any) -> Any:
    """`call` for an event loop: callbacks may be coroutines."""
    host = host or Host()
    frame = _encode({"method": method, "params": params})
    with _borrowed() as process:
        connection = _AsyncConnection(process, host)
        caller = asyncio.current_task()
        watcher = asyncio.ensure_future(connection.watch(caller))
        if connection.inbox is not None:
            threading.Thread(target=contextvars.copy_context().run, args=(connection.read_on,), daemon=True).start()
        try:
            reply = await connection.converse(frame, connection)
        except BaseException as error:
            process.kill()
            if connection.died and not caller.uncancel() and isinstance(error, asyncio.CancelledError):
                raise connection.broken or ProtocolError("Blood stopped before answering") from None
            raise
        finally:
            watcher.cancel()
            await connection.close()
    return _answered(reply, host)
