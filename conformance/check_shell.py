"""A shell command must not outlive the call that ran it, whatever ends the call. Uses real signals and processes."""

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

SCENARIOS = {
    "SIGINT to the caller": INTERRUPTED.format(act="os.kill(os.getpid(), signal.SIGINT)"),
    "Ctrl-C to the caller's process group": INTERRUPTED.format(act="os.killpg(0, signal.SIGINT)"),
    **{f"{name} to the worker": KILLED_WORKER.format(name=name) for name in ("SIGINT", "SIGTERM", "SIGKILL")},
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
