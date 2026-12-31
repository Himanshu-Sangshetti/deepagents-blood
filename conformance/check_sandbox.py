"""What a Python sandbox may do that upstream's tests leave out: odd signatures, odd responses, odd file names."""

import asyncio
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent / "shim"))

from deepagents import _blood
from deepagents.backends.protocol import ExecuteResponse, FileUploadResponse
from deepagents.backends.sandbox import BaseSandbox
from deepagents.middleware.filesystem import FilesystemMiddleware


class Shell(BaseSandbox):
    """Runs commands here. The command parameter has a name of its own, as upstream allows."""

    id = "shell"

    def __init__(self, answer=None, upload_error=None) -> None:
        self.answer, self.upload_error = answer, upload_error
        self.commands, self.options, self.uploads = [], [], []

    def execute(self, cmd, *, timeout=None):
        self.commands.append(cmd)
        self.options.append(timeout)
        if self.answer is not None:
            return self.answer
        done = subprocess.run(["sh", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        return ExecuteResponse(done.stdout.decode(errors="surrogateescape"), done.returncode)

    def upload_files(self, files):
        self.uploads += files
        for path, content in files:
            Path(path).write_bytes(content)
        return [FileUploadResponse(path, self.upload_error) for path, _ in files]

    def download_files(self, paths):
        raise NotImplementedError


@dataclass
class Extended(ExecuteResponse):
    raw: object = None


@dataclass(slots=True)
class Slotted:
    output: str
    exit_code: int | None = 0
    truncated: bool = False


def raises(kind, function, *args, **kwargs) -> None:
    try:
        result = function(*args, **kwargs)
    except kind:
        return
    raise AssertionError(f"expected {kind.__name__}, got {result!r}")


def both(box, name, *args, **kwargs):
    """The operation and its async twin, which must agree."""
    result = getattr(box, name)(*args, **kwargs)
    assert asyncio.run(getattr(box, f"a{name}")(*args, **kwargs)) == result
    return result


def check_names(root: str) -> None:
    raw, lookalike = os.fsencode(root) + b"/v\xff", f"{root}/v\ufffd"
    for name in (raw, lookalike):
        Path(os.fsdecode(name)).write_text("keep")
    box, bad = Shell(), os.fsdecode(raw)
    raises(UnicodeEncodeError, box.delete, bad)
    raises(UnicodeEncodeError, box.write, bad, "x")
    raises(UnicodeEncodeError, box.write, lookalike, "a\ud83db")
    raises(UnicodeEncodeError, box.edit, lookalike, "keep", "a\ud83db")
    raises(UnicodeEncodeError, box.execute_with_offload, "echo \udcff", "/x", max_inline_bytes=1)
    assert box.commands == [] and Path(bad).read_text() == Path(lookalike).read_text() == "keep"
    listed = both(box, "ls", root)
    assert [e["path"] for e in listed.entries] == [lookalike] and "not UTF-8" in listed.error
    ls = next(t for t in FilesystemMiddleware(backend=box).tools if t.name == "ls")
    shown = ls.func(runtime=SimpleNamespace(tool_call_id="1"), path=root)
    assert shown.status == "success" and shown.content == f"[{lookalike!r}]\n\nError: {listed.error}"
    found = both(box, "glob", "v*", root)
    assert [m["path"] for m in found.matches] == [lookalike] and found.truncation_reason == "unreadable"


def check_responses() -> None:
    line = '{"path": "/a", "is_dir": false}'
    for answer in (Extended(line, 0, raw=object()), Slotted(line)):
        assert both(Shell(answer), "ls", "/").entries == [{"path": "/a", "is_dir": False}]
        assert both(Shell(answer), "execute_with_offload", "x", "/c", max_inline_bytes=9).response is answer
    for answer in (ExecuteResponse(None, 0), *(ExecuteResponse("", code) for code in (True, 1.0, 2**70, "1"))):
        for name, *args in (("write", "/a", "x"), ("ls", "/"), ("grep", "x"), ("glob", "*"), ("edit", "/a", "x", "y"), ("delete", "/a")):
            box = Shell(answer)
            raises(TypeError, getattr(box, name), *args)
            assert box.uploads == []


def check_arguments(root: str) -> None:
    path = f"{root}/lines.txt"
    Path(path).write_text("1\n2\n3\n4\n5\n6\n7\n8\n")
    box = Shell()
    for offset, limit, first, last in (("3", "4", 4, 7), (2.7, 3.9, 3, 5)):
        page = both(box, "read", path, offset, limit)
        assert (page.start_line, page.end_line) == (first, last)
    assert "exceeds file length" in box.read(path, 2**63, 5).error
    raises(ValueError, box.read, path, "x")
    raises(TypeError, box.grep, "1", root, max_count="2")
    raises(TypeError, box.execute_with_offload, "true", "/c", max_inline_bytes=9, timeout=2.5)
    box.execute_with_offload("true", "/c", max_inline_bytes=9, timeout=7)
    assert box.options[-1] == 7
    Path(path).write_text("a a a")
    assert box.edit(path, "a", "b", replace_all=1).occurrences == 3 and Path(path).read_text() == "b b b"
    assert Shell(upload_error=5).write(path, "x").error == f"Failed to write file '{path}': 5"


def check_override(root: str) -> None:
    class Quiet(Shell):
        def _write_preflight(self, file_path):
            return None

        async def _awrite_preflight(self, file_path):
            return None

    box = Quiet()
    assert both(box, "write", f"{root}/q", "x").error is None and box.commands == []
    box = Shell()
    assert both(box, "write", f"{root}/new/q", "x").error is None and len(box.commands) == 2


if __name__ == "__main__":
    logging.disable()  # The left-out name is warned about on purpose.
    with tempfile.TemporaryDirectory() as root:
        check_names(root)
    with tempfile.TemporaryDirectory() as root:
        check_responses()
        check_arguments(root)
        check_override(root)
    _blood._shutdown()
