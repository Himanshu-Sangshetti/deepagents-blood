"""Checks of the shim itself: interrupted RPC processes are retired, and ported modules are not answered by stubs."""

import asyncio
import subprocess
import sys
import threading
import types
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / "shim"))

from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from deepagents import _blood
from deepagents.graph import create_deep_agent
from test_agent_semantics import REPLACED


async def check_cancellation() -> None:
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    processes = []

    def blocked_read(process):
        processes.append(process)
        loop.call_soon_threadsafe(started.set)
        return process.stdout.readline()

    with patch.object(_blood, "_read", blocked_read), patch.object(_blood, "_send", return_value=None):
        task = asyncio.create_task(_blood.acall("pending"))
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("the interrupted request did not propagate cancellation")

    (process,) = processes
    assert process.returncode is not None
    assert process.stdin.closed and process.stdout.closed
    assert _blood._idle.empty()
    try:
        await _blood.acall("unknown")
    except _blood.NotPortedError:
        pass
    assert _blood._idle.qsize() == 1
    _blood._shutdown()


def check_kept_processes() -> None:
    """Many runs at once each hold a process, and most of those end with them."""
    _blood._shutdown()
    count = 3 * _blood.KEPT_PROCESSES
    together, spawned, spawn = threading.Barrier(count), [], _blood._spawn

    def kept():
        spawned.append(process := spawn())
        return process

    def hold() -> None:
        with _blood._borrowed():
            together.wait(30)

    with patch.object(_blood, "_spawn", kept):
        threads = [threading.Thread(target=hold) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert len(spawned) == count
    assert _blood._idle.qsize() == sum(p.poll() is None for p in spawned) == _blood.KEPT_PROCESSES
    _blood._shutdown()


def peer(script):
    return subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )


async def check_frames() -> None:
    bad = peer("input(); print('{}'); print('{\"result\":\"stale\"}')")
    before = _blood.calls()
    with patch.object(_blood, "_spawn", return_value=bad):
        try:
            _blood.call("malformed")
        except _blood.ProtocolError:
            pass
        else:
            raise AssertionError("malformed response accepted")
    assert _blood.calls() == before and _blood._idle.empty()
    assert bad.returncode is not None

    future = asyncio.get_running_loop().create_future()
    future.set_result("π!")
    host = _blood.Host({"leaf": lambda params, handler: future})
    child = peer("input(); print('{\"callback\":\"leaf\",\"params\":{}}'); print(input())")
    with patch.object(_blood, "_spawn", return_value=child):
        assert await _blood.acall("wrap", host=host) == "π!"
    _blood._shutdown()

    blocked = peer("import time; time.sleep(5)")
    with patch.object(_blood, "_spawn", return_value=blocked):
        try:
            await asyncio.wait_for(_blood.acall("large", data="x" * 1048576), timeout=0.2)
        except TimeoutError:
            pass
        else:
            raise AssertionError("blocked write did not time out")
    assert blocked.returncode is not None and _blood._idle.empty()


def refused(text, function, *args, **kwargs):
    try:
        function(*args, **kwargs)
    except UnicodeEncodeError as error:
        assert error.object == text
    else:
        raise AssertionError(f"{text!r} was accepted")


def check_surrogates() -> None:
    """Text UTF-8 cannot carry is refused, never replaced: a path with a replaced character names another file."""
    bad = "/v\udcff"
    with patch.object(_blood, "_spawn", side_effect=AssertionError("a refused request reached Blood")):
        refused(bad, _blood.call, "backends.filesystem.delete", file_path=bad)
        refused(bad, _blood.call, "any", nested=[{"deep": (bad,)}])
        refused(bad, _blood.call, "any", files={bad: None})
        refused("\ud83d\ude00", _blood.call, "any", content="\ud83d\ude00")
        for method in ("backends.state.write", "backends.store.write"):
            refused(bad, _blood.call, method, files={}, arguments={"file_path": bad, "content": "x"})
            refused(bad, _blood.call, method, files={"/a": {"content": bad}}, arguments={})

    written = _blood.call("backends.state.write", files={}, arguments={"file_path": "/a", "content": "\ude00 \ud83d\ude00"})
    assert written["update"]["/a"]["content"] == "\ufffd \U0001f600"

    def fail(params, handler):
        raise ValueError(bad)

    child = peer("import json; input(); print('{\"callback\":\"leaf\",\"params\":{}}'); print(json.dumps({'error': json.loads(input())['error']}))")
    with patch.object(_blood, "_spawn", return_value=child), patch.object(_blood, "_idle", _blood.queue.SimpleQueue()):
        try:
            _blood.call("leaf", host=_blood.Host({"leaf": fail}))
        except ValueError as error:
            assert str(error) == bad
        else:
            raise AssertionError("the callback's exception was lost")
        _blood._shutdown()
    _blood._shutdown()


def check_submodules() -> None:
    from deepagents.middleware import _fs_interrupt, permissions

    for module in (_fs_interrupt, permissions):
        assert isinstance(module, types.ModuleType), f"{module!r} is a stub"


def check_references() -> None:
    """Lanes keep objects from several threads, and each reference must name its own object."""
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for _ in range(20):
            host, wrong = _blood.Host(), []

            def keep(host=host, wrong=wrong):
                for value in [object() for _ in range(500)]:
                    if host.kept(host.keep(value)) is not value:
                        wrong.append(value)

            threads = [threading.Thread(target=keep) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            assert not wrong, f"{len(wrong)} references name another object"
    finally:
        sys.setswitchinterval(interval)


def blood_dies_during(tool_calls: int, *, is_async: bool, model_hangs: bool = False) -> None:
    """A dead Blood process ends the run at once, though a tool or the model has not answered."""
    gate, started, processes = threading.Event(), threading.Event(), []

    def wait() -> str:
        """Wait."""
        started.set()
        gate.wait(20)
        return "late"

    async def await_() -> str:
        started.set()
        await asyncio.sleep(20)
        return "late"

    class Model(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        async def _agenerate(self, *args, **kwargs):
            if model_hangs:
                await await_()
            return await super()._agenerate(*args, **kwargs)

    replaced = [type(name, (AgentMiddleware,), {})() for name in REPLACED]
    asked = AIMessage("", tool_calls=[{"name": "wait", "args": {}, "id": str(i)} for i in range(tool_calls)])
    agent = create_deep_agent(
        model=Model(messages=iter([asked, AIMessage("done")])),
        middleware=replaced,
        tools=[StructuredTool.from_function(wait, coroutine=await_)],
    )
    spawn = _blood._spawn

    def spawned():
        processes.append(spawn())
        return processes[-1]

    def kill() -> None:
        assert started.wait(10)
        processes[-1].kill()

    _blood._shutdown()
    with patch.object(_blood, "_spawn", spawned):
        killer = threading.Thread(target=kill)
        killer.start()
        before = time.monotonic()
        try:
            if is_async:
                asyncio.run(agent.ainvoke({"messages": ["hi"]}))
            else:
                agent.invoke({"messages": ["hi"]})
        except _blood.ProtocolError:
            pass
        else:
            raise AssertionError("the run outlived Blood")
        finally:
            took = time.monotonic() - before
            gate.set()
            killer.join()
    assert took < 10, f"{took:.1f} s to notice"
    assert _blood._idle.empty()


def check_death() -> None:
    for tool_calls in (1, 2):
        for is_async in (False, True):
            blood_dies_during(tool_calls, is_async=is_async)
    blood_dies_during(1, is_async=True, model_hangs=True)


if __name__ == "__main__":
    check_kept_processes()
    check_death()
    check_surrogates()
    check_submodules()
    check_references()
    asyncio.run(check_cancellation())
    asyncio.run(check_frames())
