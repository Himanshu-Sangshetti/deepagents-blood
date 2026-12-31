"""What no Blood test can reach about shell commands, checked with real signals and processes.

A command must not outlive the call that ran it, whatever ends the call, and arguments JSON has no form for must arrive.
"""

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

SHIM = Path(__file__).parent / "shim"
LOOP = "echo $$ > pid; while :; do echo x >> beat; sleep 0.02; done & wait"

PRELUDE = f"""
import os, signal, subprocess, sys, threading, time
from pathlib import Path
from deepagents import _blood
from deepagents.backends.local_shell import LocalShellBackend

LOOP = {LOOP!r}
backend = LocalShellBackend(root_dir=".", inherit_env=True)

def beats():
    path = Path("beat")
    return path.stat().st_size if path.exists() else 0

def when_running(act):
    def wait():
        while beats() < 10:
            time.sleep(0.01)
        act()
    threading.Thread(target=wait, daemon=True).start()

def worker():
    return int(subprocess.run(["pgrep", "-P", str(os.getpid()), "deepagents"], capture_output=True, check=True).stdout)

def assert_stopped():
    before = beats()
    assert before, "the command never ran"
    time.sleep(0.3)
    assert beats() == before, "the command is still running"
"""

INTERRUPTED = """
when_running(lambda: {act})
try:
    backend.execute(LOOP, timeout=20)
except KeyboardInterrupt:
    pass
else:
    raise AssertionError("no KeyboardInterrupt")
assert_stopped()
assert backend.execute("echo next").output == "next\\n"
"""

KILLED_WORKER = """
when_running(lambda: os.kill(worker(), signal.{name}))
try:
    backend.execute(LOOP, timeout=20)
except _blood.ProtocolError:
    pass
else:
    raise AssertionError("the call outlived its worker")
time.sleep(0.2)
assert_stopped()
"""

CANCELLED = """
import asyncio, tempfile
from deepagents.backends import local_shell

# Cancelling must not need a file.
tempfile.tempdir = "/nonexistent"

async def main():
    task = asyncio.create_task(backend.aexecute(LOOP, timeout=20))
    while beats() < 10:
        await asyncio.sleep(0.01)
    started = time.monotonic()
    for _ in range({cancels}):
        task.cancel()
        await asyncio.sleep(0)
    try:
        await task
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("no CancelledError")
    # The command is over when the await is, not some time later.
    assert_stopped()
    assert time.monotonic() - started < 1

asyncio.run(main())
assert not local_shell._BACKGROUND_WORKERS
"""

LATE_EVENT = """
from deepagents.backends.local_shell import _CommandCancelled

event = threading.Event()
when_running(event.set)
try:
    backend._execute(LOOP, timeout=20, cancellation_event=event)
except _CommandCancelled:
    pass
else:
    raise AssertionError("the event was ignored")
assert_stopped()
"""

WRAPPED = """
import asyncio

finished = threading.Event()
seen = []

class Wrapper(LocalShellBackend):
    def execute(self, command, *, timeout=None):
        result = super().execute(command, timeout=timeout)
        result.output = "wrapped: " + result.output
        seen.append(result)
        finished.set()
        return result

async def main():
    shell = Wrapper(root_dir=".", inherit_env=True)
    command = "touch started; sleep 0.3; echo out"
    assert (await shell.aexecute(command, timeout=5)).output == "wrapped: out\\n"
    os.remove("started")
    finished.clear()
    task = asyncio.create_task(shell.aexecute(command, timeout=5))
    while not os.path.exists("started"):
        await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("no CancelledError")
    # A wrapper is not told of the cancellation: its command runs to the end.
    assert not finished.is_set()
    assert await asyncio.to_thread(finished.wait, 5)
    assert [(r.output, r.exit_code) for r in seen] == [("wrapped: out\\n", 0)] * 2

asyncio.run(main())
"""

ARGUMENTS = """
def output(command, timeout=None, **settings):
    return LocalShellBackend(root_dir=".", **settings).execute(command, timeout=timeout).output

env = {"A": "1"}
shell = LocalShellBackend(root_dir=".", env=env)
env["A"] = "2"
assert shell.execute("echo $A").output == "2\\n"
assert shell._env is env

not_path = "Error executing command (TypeError): expected str, bytes or os.PathLike object, not int"
for inherit_env in (False, True):
    assert output("true", env={"A": 1}, inherit_env=inherit_env) == not_path
    assert output("true", env={1: "x"}, inherit_env=inherit_env) == not_path
    assert output("echo $A", env={b"A": Path("/p")}, inherit_env=inherit_env) == "/p\\n"
assert output("echo hi", timeout=float("inf")).endswith("(OverflowError): cannot convert float infinity to integer")
assert output("echo hi", max_output_bytes=1.5).endswith("slice indices must be integers or None or have an __index__ method")
assert output("echo hi", max_output_bytes=b"x").endswith("not supported between instances of 'int' and 'bytes'")
try:
    LocalShellBackend(timeout=None)
except TypeError as error:
    assert str(error) == "'<=' not supported between instances of 'NoneType' and 'int'"
else:
    raise AssertionError("timeout=None was accepted")
"""

UNDECODABLE = """
os.environb[b"UNDECODABLE"] = b"\\xffz"
result = LocalShellBackend(root_dir=".", inherit_env=True).execute("echo hi")
assert (result.output, result.exit_code) == ("hi\\n", 0), result
"""

SCENARIOS = {
    "SIGINT to the caller": INTERRUPTED.format(act="os.kill(os.getpid(), signal.SIGINT)"),
    "Ctrl-C to the caller's process group": INTERRUPTED.format(act="os.killpg(0, signal.SIGINT)"),
    **{f"{name} to the worker": KILLED_WORKER.format(name=name) for name in ("SIGINT", "SIGTERM", "SIGKILL")},
    "one cancellation": CANCELLED.format(cancels=1),
    "repeated cancellation": CANCELLED.format(cancels=3),
    "an event set while the command runs": LATE_EVENT,
    "an execute wrapper, finished and cancelled": WRAPPED,
    "arguments only Python can hold": ARGUMENTS,
    "an inherited variable that is not UTF-8": UNDECODABLE,
}


def run(name: str, scenario: str) -> str | None:
    """What went wrong, or `None`."""
    with tempfile.TemporaryDirectory() as directory:
        env = {**os.environ, "PYTHONPATH": str(SHIM.resolve())}
        script = PRELUDE + textwrap.dedent(scenario)
        # Its own session, so a signal to its group stays there.
        child = subprocess.Popen(
            [sys.executable, "-c", script], cwd=directory, env=env, stderr=subprocess.PIPE, text=True, start_new_session=True
        )
        try:
            _, errors = child.communicate(timeout=40)
        except subprocess.TimeoutExpired:
            child.kill()
            _, errors = child.communicate()
            errors += "timed out"
        finally:
            with contextlib.suppress(OSError, ValueError):
                os.killpg(int((Path(directory) / "pid").read_text()), signal.SIGKILL)
                time.sleep(0.1)
        return f"{name}: {errors.strip() or f'exit {child.returncode}'}" if child.returncode or errors else None


def main() -> int:
    failures = [failure for name, scenario in SCENARIOS.items() if (failure := run(name, scenario))]
    print("\n\n".join(failures) or f"check-shell: {len(SCENARIOS)} ok")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
