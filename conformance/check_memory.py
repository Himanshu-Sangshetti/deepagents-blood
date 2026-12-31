"""Compare the memory middleware with upstream on the same inputs.

The child process runs once against upstream and once against the Blood shim; the parent asserts
they answer identically. No network calls and no backend I/O: the test backend answers in Python.

    .venv/bin/python conformance/check_memory.py
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
UPSTREAM = REPO / ".upstream/repo/libs/deepagents"
SHIM = HERE / "shim"


def comment_cases() -> list[str]:
    cases = [
        "<!-- a -->\nkeep\n",
        "preamble\n<!--\n line one\n line two\n-->\npostamble\n",
        "<!-- deepagents:start -->\n- name\n<!-- deepagents:end -->\n",
        "Never write `<!-- x -->` in JSX.",
        "Comments open with `<!--` and close with `-->`.",
        "Use `` `<!--` `` literally.",
        "```html\n<!-- generated -->\n<div></div>\n```",
        "~~~\n<!-- header -->\n~~~",
        "~~~ ~~~\n<!-- keep -->",
        "   ~~~ ~~~\n<!-- keep -->",
        "~~~x~~~\ncode\n~~~\n<!-- hide -->",
        "- step\n    ```bash\n    grep -v '<!--' notes.md\n    ```",
        "```\n<!-- unclosed fence\nstill code -->",
        "```py``` is the syntax\n<!-- note -->\nmore\n",
        "Filter with `grep -v \"<!--\"`.\n## Required\n<!-- start -->\n- Keep me.\n<!-- end -->\n",
        "<!---->x<!--->y<!-- open",
        "a ``b`` c",
        "```\r\ncode\n```\r\n",
        "\n```\n```",
    ]
    rng = random.Random(20261231)
    alphabet = ["`", "~", "<", ">", "!", "-", "\n", " ", "\t", "a", "p", "y", "\r"]
    for _ in range(1000):
        cases.append("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 28))))
    return cases


def comment_output(mode: str) -> list[str]:
    del mode
    from deepagents.middleware.memory import MemoryMiddleware

    middleware = MemoryMiddleware(backend=None, sources=["/a"], system_prompt="{agent_memory}")
    return [middleware._format_agent_memory({"/a": text}) for text in comment_cases()]


def template_cases() -> list[str]:
    cases = [
        "{agent_memory}",
        "{agent_memory}{agent_memory:}",
        "{agent_memory!s}",
        "{agent_memory!r}",
        "{agent_memory!a}",
        "{agent_memory:>5}",
        "{agent_memory:<5}",
        "{agent_memory:^5}",
        "{agent_memory:*^7}",
        "{agent_memory:.2}",
        "{agent_memory:10.2}",
        "{agent_memory:>10.2}",
        "{agent_memory:5}",
        "{agent_memory:05}",
        "{agent_memory:0>5}",
        "{agent_memory:>05}",
        "{agent_memory:>}",
        "{agent_memory:s}",
        "{agent_memory:>5s}",
        "{agent_memory[0]}",
        "{agent_memory[1:3]}",
        "{agent_memory[-1]}",
        "{agent_memory[99]}",
        "{agent_memory!s:>5}",
        "{agent_memory!r:>10}",
        "{agent_memory.foo}",
        "{agent_memory.__class__}",
        "{agent_memory.}",
        "{[",
        "{:}",
        "{!s}",
        "{0.x}",
        "{agent_memory",
        "{",
        "{ ",
        "{agent_memory}}",
        "{{agent_memory}}",
        "{{{agent_memory}}}",
        "{agent_memory!x}",
        "{agent_memory!}",
        "{agent_memory:zzz}",
        "{agent_memory:d}",
        "{agent_memory:>5d}",
        "{agent_memory:+5}",
        "{agent_memory:=5}",
        "{agent_memory:{}}",
        "{agent_memory[}",
        "{agent_memory[0}",
        "{x}",
        "{1}",
        "{-1}",
        "{agent_memory:é>30}",
        "{agent_memory:é^30}",
        "{agent_memory}{agent_memory:é}",
        "{agent_memory}{agent_memory!é}",
        "{agent_memory}{agent_memory:é{agent_memory}}",
        "{agent_memory}{agent_memory!rx}",
    ]
    rng = random.Random(20261230)
    fills = ["", " ", "*", "é", "日", "😀"]
    aligns = ["", ">", "<", "^", "="]
    widths = ["", "0", "12", "30"]
    precisions = ["", ".2", ".0"]
    types = ["", "s", "é", "日"]
    conversions = ["", "!s", "!r", "!a", "!é", "!日", "!rx"]
    prefixes = ["", "é ", "日:", "😀"]
    suffixes = ["", " é", " 日", " 😀"]
    for _ in range(200):
        fill = rng.choice(fills)
        align = rng.choice(aligns) or (rng.choice([">", "<", "^", "="]) if fill else "")
        spec = fill + align + rng.choice(widths) + rng.choice(precisions) + rng.choice(types)
        template = rng.choice(prefixes) + "{agent_memory" + rng.choice(conversions)
        if spec and rng.choice([True, True, False]):
            template += ":" + spec
        template += "}" + rng.choice(suffixes)
        if rng.random() < 0.2:
            template += "|{agent_memory}"
        cases.append(template)
    return cases


def template_output(mode: str) -> list[dict[str, Any]]:
    del mode
    from deepagents.middleware.memory import MemoryMiddleware

    middleware = MemoryMiddleware(backend=None, sources=["/s"], system_prompt="{agent_memory}")
    outputs = []
    for template in template_cases():
        def render(template: str = template) -> str:
            return middleware._format_agent_memory({"/s": "Ab"}, template)

        try:
            outputs.append({"case": template, "result": render()})
        except Exception as error:  # noqa: BLE001  # Compare upstream's and Blood's errors.
            outputs.append({"case": template, "error": type(error).__name__, "message": str(error)})
    return outputs


def clean(value: Any) -> Any:
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    return value


def load_cases() -> list[tuple[str, list[Any]]]:
    from deepagents.backends.protocol import FILE_NOT_FOUND, FileDownloadResponse

    return [
        ("valid", [FileDownloadResponse(path="/a", content=b"# A\n"), FileDownloadResponse(path="/b", content=b"")]),
        ("missing", [FileDownloadResponse(path="/a", error=FILE_NOT_FOUND)]),
        ("denied", [FileDownloadResponse(path="/a", error="permission_denied")]),
        (
            "mixed",
            [
                FileDownloadResponse(path="/a", content=b"alpha"),
                FileDownloadResponse(path="/b", error=FILE_NOT_FOUND),
                FileDownloadResponse(path="/c", content=b"gamma"),
            ],
        ),
        ("utf8-single", [FileDownloadResponse(path="/a", content=b"\xff")]),
        ("utf8-truncated", [FileDownloadResponse(path="/a", content=b"ok\xc3")]),
        ("utf8-continuation", [FileDownloadResponse(path="/a", content=b"\xc3\x28")]),
    ]


class FakeBackend:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies
        self.calls = 0

    def download_files(self, paths: list[str]) -> list[Any]:
        del paths
        self.calls += 1
        return self.replies

    async def adownload_files(self, paths: list[str]) -> list[Any]:
        return self.download_files(paths)


def capture(call: Any) -> dict[str, Any]:
    try:
        value = call()
    except Exception as error:  # noqa: BLE001  # Compare upstream's and Blood's errors.
        row: dict[str, Any] = {
            "error": type(error).__name__,
            "message": str(error),
            "is_value_error": isinstance(error, ValueError),
        }
        if isinstance(error, UnicodeDecodeError):
            row["unicode"] = {
                "encoding": error.encoding,
                "object": error.object.hex(),
                "start": error.start,
                "end": error.end,
                "reason": error.reason,
            }
        return row
    return {"result": clean(value), "calls": None}


def load_output(mode: str) -> list[dict[str, Any]]:
    del mode
    from deepagents.middleware.memory import MemoryMiddleware

    outputs: list[dict[str, Any]] = []
    for name, replies in load_cases():
        middleware = MemoryMiddleware(backend=FakeBackend(replies), sources=["/a", "/b", "/c"])
        sync = capture(lambda mw=middleware: mw.before_agent({}, None, {}))
        async_row = capture(lambda mw=middleware: asyncio.run(mw.abefore_agent({}, None, {})))
        outputs.append({"case": name, "sync": sync, "async": async_row})
    return outputs


def scenarios(mode: str) -> dict[str, Any]:
    return {"comments": comment_output(mode), "templates": template_output(mode), "loading": load_output(mode)}


def child() -> int:
    mode = os.environ["MEMORY_CHECK_MODE"]
    print(json.dumps(scenarios(mode), sort_keys=True))
    return 0


def parent() -> int:
    outputs = {}
    for mode, package in (("upstream", UPSTREAM), ("shim", SHIM)):
        env = {**os.environ, "MEMORY_CHECK_MODE": mode, "PYTHONPATH": str(package)}
        result = subprocess.run([sys.executable, __file__], cwd=REPO, env=env, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            sys.stderr.write(result.stderr)
            sys.exit(f"memory: {mode} failed")
        outputs[mode] = json.loads(result.stdout)
    if outputs["upstream"] != outputs["shim"]:
        for key in outputs["upstream"]:
            if outputs["upstream"][key] != outputs["shim"][key]:
                upstream = outputs["upstream"][key]
                shim = outputs["shim"][key]
                if isinstance(upstream, list) and isinstance(shim, list):
                    for index, (a, b) in enumerate(zip(upstream, shim, strict=False)):
                        if a != b:
                            print(f"memory: {key}[{index}] differs")
                            print("upstream:", json.dumps(a, sort_keys=True))
                            print("shim:", json.dumps(b, sort_keys=True))
                            break
                    else:
                        print(f"memory: {key} differs in length ({len(upstream)} vs {len(shim)})")
                else:
                    print(f"memory: {key} differs")
                    print("upstream:", json.dumps(upstream, sort_keys=True))
                    print("shim:", json.dumps(shim, sort_keys=True))
        return 1
    print(
        f"memory: ok ({len(outputs['upstream']['comments'])} comment cases, "
        f"{len(outputs['upstream']['templates'])} template cases, {len(outputs['upstream']['loading'])} loading cases)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(child() if "MEMORY_CHECK_MODE" in os.environ else parent())
