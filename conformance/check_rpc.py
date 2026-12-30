"""Cancellation must retire the interrupted RPC process without disturbing the pool."""

import asyncio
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

    process, = processes
    assert process.returncode is not None
    assert process.stdin.closed and process.stdout.closed
    assert _blood._idle.empty()
    try:
        await _blood.acall("unknown")
    except _blood.NotPortedError:
        pass
    assert _blood._idle.qsize() == 1


if __name__ == "__main__":
    asyncio.run(check_cancellation())
