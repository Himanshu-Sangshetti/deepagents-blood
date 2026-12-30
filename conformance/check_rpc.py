"""Cancellation must retire the interrupted RPC process without disturbing the pool."""

import asyncio
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / "shim"))

from deepagents import _blood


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


if __name__ == "__main__":
    asyncio.run(check_cancellation())
    asyncio.run(check_frames())
