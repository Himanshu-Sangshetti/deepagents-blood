"""The only road from this package to behaviour: calls into the Blood binary.

Everything else here is declarations and marshalling. See conformance/README.md.
"""

from __future__ import annotations

import atexit
import builtins
import json
import os
import queue
import subprocess
from pathlib import Path
from typing import Any

BINARY = Path(os.environ.get("DEEPAGENTS_BLOOD", Path(__file__).parents[3] / "deepagents"))


class NotPortedError(NotImplementedError):
    """Blood does not have this part of the SDK yet."""


_idle: queue.SimpleQueue[subprocess.Popen[bytes]] = queue.SimpleQueue()
_calls = 0
_exceptions: dict[str, type[Exception]] = {"NotImplementedError": NotPortedError}


def calls() -> int:
    """How many requests Blood has answered. The scoreboard ignores a pass that made none."""
    return _calls


def raises[E: type[Exception]](cls: E) -> E:
    """Let Blood raise `cls` by name."""
    _exceptions[cls.__name__] = cls
    return cls


def _spawn() -> subprocess.Popen[bytes]:
    process = subprocess.Popen([str(BINARY), "rpc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    atexit.register(process.kill)
    return process


def _well_formed(text: str) -> str:
    """Blood text is UTF-8. Join surrogate pairs and replace lone surrogates, which UTF-8 cannot carry."""
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _encode(request: dict[str, Any]) -> bytes:
    try:
        return json.dumps(request, ensure_ascii=False).encode() + b"\n"
    except UnicodeEncodeError:
        return _well_formed(json.dumps(request, ensure_ascii=False)).encode() + b"\n"


def call(method: str, **params: Any) -> Any:
    """Run one Blood function. Its failures come back as the Python exception they name."""
    global _calls
    try:
        process = _idle.get_nowait()
    except queue.Empty:
        process = _spawn()
    process.stdin.write(_encode({"method": method, "params": params}))
    process.stdin.flush()
    line = process.stdout.readline()
    if not line:
        raise RuntimeError(f"Blood exited with {process.wait()} during {method}")
    _idle.put(process)
    reply = json.loads(line)
    if "error" in reply:
        kind, message = reply["error"]["type"], reply["error"]["message"]
        cls = _exceptions.get(kind) or getattr(builtins, kind, RuntimeError)
        if cls is not NotPortedError:
            _calls += 1
        raise cls(message)
    _calls += 1
    return reply["result"]
