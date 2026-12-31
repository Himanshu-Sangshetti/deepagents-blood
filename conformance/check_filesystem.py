"""Run the filesystem middleware of upstream and of Blood on the same random calls, and compare every answer.

    .venv/bin/python conformance/check_filesystem.py [ROUNDS]

Each side runs in a process of its own, on a fresh copy of the same files under the same path.
"""

import asyncio
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Both sides use the same folder, and every run of this check its own.
FILES = Path(os.environ.get("CHECK_FILES", ""))
SIDES = {"upstream": ROOT / ".upstream/repo/libs/deepagents", "blood": ROOT / "conformance/shim"}
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
WORDS = ["needle", "NEEDLE", "é", "日本", "a.*b", "", " ", "\t", "x" * 40, "y" * 2500, "\u2028", "\x0c", "{file_path}", "@@"]
PATHS = ["/", "/a.txt", "/dir", "/dir/", "/dir/b.py", "/dir/deep/c.md", "/empty.txt", "/secret/k.txt", "/link.txt", "/pic.png", "/none",
         "a.txt", "../x", "/a/../b", "~/x", "C:\\x", "/new/file.txt", "", "/crlf.txt", "/long.txt", "/loop"]


def clear():
    # A call may have deleted the root and written a file there.
    if FILES.is_file():
        FILES.unlink()
    shutil.rmtree(FILES, ignore_errors=True)


def make_files(rng):
    clear()
    for name in ("a.txt", "dir/b.py", "dir/deep/c.md", "secret/k.txt", "long.txt"):
        path = FILES / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text(rng, 60 if name == "long.txt" else 8), newline="")
    (FILES / "empty.txt").write_text("")
    (FILES / "crlf.txt").write_bytes(b"one\r\ntwo\r\n\r\n")
    (FILES / "pic.png").write_bytes(b"\x89PNG")
    (FILES / "link.txt").symlink_to(FILES / "secret/k.txt")
    (FILES / "loop").mkdir()
    (FILES / "loop/a.txt").write_text("needle")
    (FILES / "loop/self").symlink_to(FILES / "loop/self")


def stored():
    """The texts of long messages kept in files. Their random names would change the order of later answers."""
    folder = FILES / "conversation_history"
    texts = sorted(p.read_text() for p in folder.glob("*")) if folder.is_dir() else []
    shutil.rmtree(folder, ignore_errors=True)
    return texts


def text(rng, lines):
    return "\n".join(" ".join(rng.choices(WORDS, k=rng.randint(0, 4))) for _ in range(rng.randint(0, lines)))


def tool_call(rng):
    path = rng.choice(PATHS)
    name = rng.choice(["ls", "read_file", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "grep", "execute"])
    args = {
        "ls": {"path": path},
        "read_file": {"file_path": path, "offset": rng.choice([0, 0, 1, 5, 100, -3]), "limit": rng.choice([1000, 1, 3, 0, -1])},
        "write_file": {"file_path": path, "content": text(rng, 5)},
        "edit_file": {"file_path": path, "old_string": rng.choice(WORDS), "new_string": rng.choice(WORDS), "replace_all": rng.random() < 0.5},
        "delete": {"file_path": path},
        "glob": {"pattern": rng.choice(["*", "**", "**/*.md", "*.txt", "dir/**", "/dir/*", "../*", "[", "{a,b}.*"]), "path": rng.choice([None, path])},
        "grep": {"pattern": rng.choice(WORDS[:8]), "path": rng.choice([None, path]), "glob": rng.choice([None, "*.txt", "*.py"]),
                 "output_mode": rng.choice(["files_with_matches", "content", "count"]), "max_count": rng.choice([None, 1, 3]),
                 "ignore_case": rng.random() < 0.3},
        "execute": {"command": rng.choice(["echo hi", "exit 3", "printf 'a\\nb'; echo e >&2", "true"]), "timeout": rng.choice([None, 5, -1, 9999])},
    }[name]
    if rng.random() < 0.2:
        args = {k: v for k, v in args.items() if v is not None}
    return name, args


def bad_args(rng):
    name, args = tool_call(rng)
    for key in list(args):
        roll = rng.random()
        if roll < 0.2:
            del args[key]
        elif roll < 0.6:
            args[key] = rng.choice([None, 1, 0, -1, 2, 1.0, 1.5, 1e30, "+1", "-1_0", "1__0", "1.", "1.5", "", True, "1", "x", " 7 ", "1_0", "1.0", "yes", "OFF", [], {}, "content"])
    if rng.random() < 0.2:
        args["extra"] = 1
    return name, args


def messages(rng):
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    def content():
        body = text(rng, 14)
        if rng.random() < 0.5:
            return body
        image = rng.choice([
            {"type": "image", "base64": "AAAA", "mime_type": "image/png"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA", "detail": "low"}},
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
            {"type": "file", "source_type": "base64", "data": "AAAA", "mime_type": "application/pdf"},
            {"type": "file", "source_type": "text", "text": "plain", "id": rng.choice(["b1", None])},
            {"type": "image", "source_type": "url", "url": "https://example.com/a.png", "id": "b1", "note": None, "x": 1},
            {"type": "audio", "source_type": "id", "id": "f1", "mime_type": "audio/wav"},
            {"type": "file", "file": {"file_data": "data:application/pdf;base64,AAAA", "filename": "a.pdf"}},
            {"type": "file", "file": {"file_id": "f1", "x": 1}, "id": "b1"},
            {"type": "input_audio", "input_audio": {"data": "AAAA", "format": "wav"}},
            {"type": "image_url", "image_url": "https://example.com/a.png", "detail": "high"},
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}, "id": "b1"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}, "cache_control": {"type": "ephemeral"}},
            {"type": "document", "source": {"type": "url", "url": "https://example.com/a.pdf"}, "title": None},
            {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "plain"}},
            {"type": "odd", "x": 1},
        ])
        return rng.sample([{"type": "text", "text": body}, image, {"type": "text", "text": text(rng, 3)}], k=rng.randint(1, 3))

    out = [HumanMessage(content(), id="h0")]
    for i in range(rng.randint(0, 3)):
        out.append(AIMessage("", id=f"a{i}", tool_calls=[{"name": "t", "args": {}, "id": f"{i}-{k}"} for k in range(2)]))
        for k in range(2):
            out.append(ToolMessage(content(), tool_call_id=f"{i}-{k}", name="t", id=f"t{i}{k}"))
            if rng.random() < 0.4:
                out.append(HumanMessage(content(), id=f"m{i}{k}", additional_kwargs={"read_file_media_result": True}))
    for i in range(rng.randint(0, 2)):
        out.append(HumanMessage(content(), id=f"n{i}", additional_kwargs=rng.choice([{}, {"lc_source": "x"}, {"lc_evicted_to": "/old"}])))
    return out


def dump(message):
    return {"type": message.type, **{k: v for k, v in message.model_dump().items() if v not in (None, {}, [])}}


def runtime(call_id="call/1"):
    from langchain.tools import ToolRuntime

    return ToolRuntime(state={}, context=None, config={}, stream_writer=None, tool_call_id=call_id, store=None)


def middlewares(rng):
    from deepagents.backends import FilesystemBackend, LocalShellBackend
    from deepagents.middleware.filesystem import FilesystemMiddleware, FilesystemPermission

    rules = [
        FilesystemPermission(operations=["read", "write"], paths=["/secret/**"], mode="deny"),
        FilesystemPermission(operations=["write"], paths=["/dir/deep/**"], mode="deny"),
    ]
    disk = FilesystemBackend(root_dir=FILES, virtual_mode=True)
    shell = LocalShellBackend(root_dir=FILES, virtual_mode=True)
    limits = {"tool_token_limit_before_evict": rng.choice([None, 0, 60, 120, 400]), "human_message_token_limit_before_evict": rng.choice([None, 20, 60])}
    prompt = rng.choice([None, " Use tools. "])
    return [
        FilesystemMiddleware(backend=disk, system_prompt=prompt, **limits),
        FilesystemMiddleware(backend=disk, permissions=rules, offload_binary_content=True, **limits),
        FilesystemMiddleware(backend=shell, system_prompt=prompt, grep_max_count=2, **limits),
    ]


def attempt(function):
    try:
        return function()
    except Exception as error:  # noqa: BLE001
        return f"{type(error).__name__}: {error}"


def model_call(middleware, rng, *, is_async, refuse):
    from langchain.agents.middleware.types import ModelRequest, ModelResponse
    from langchain_core.exceptions import ModelInvalidRequestError
    from langchain_core.messages import AIMessage, SystemMessage

    history = messages(rng)
    seen = []
    system = rng.choice([None, SystemMessage("Be brief."), SystemMessage([{"type": "text", "text": "Be brief."}])])
    request = ModelRequest(model=None, messages=history, system_message=system, tools=list(middleware.tools), state={"messages": history})

    def handler(request):
        seen.append({
            "messages": [dump(m) for m in request.messages],
            "system": None if request.system_message is None else dump(request.system_message),
            "tools": [(t.name, t.description) for t in request.tools],
        })
        if refuse and len(seen) == 1:
            raise ModelInvalidRequestError("no")
        return ModelResponse(result=[AIMessage("ok")])

    async def ahandler(request):
        return handler(request)

    def run():
        if is_async:
            return asyncio.run(middleware.awrap_model_call(request, ahandler))
        return middleware.wrap_model_call(request, handler)

    def outcome():
        response = run()
        command = getattr(response, "command", None)
        if command is None:
            return "plain"
        return {k: [dump(m) for m in v] if k == "messages" else v for k, v in command.update.items()}

    return [attempt(outcome), seen]


def tool_wrap(middleware, rng, *, is_async):
    from langchain.agents.middleware.types import ToolCallRequest
    from langchain_core.messages import AIMessage, ToolMessage
    from langgraph.types import Command

    calls = [{"name": n, "args": a, "id": str(i), "type": "tool_call"} for i, (n, a) in enumerate(tool_call(rng) for _ in range(3))]
    results = [m for m in messages(rng) if isinstance(m, ToolMessage)] or [ToolMessage("z" * 900, tool_call_id="c/2")]
    result = rng.choice([results[0], Command(update={"messages": results, "k": 1})])
    call = rng.choice([calls[-1], {**calls[-1], "name": "other"}])
    request = ToolCallRequest(tool_call=call, tool=None, state={"messages": [AIMessage("", tool_calls=calls)]}, runtime=None)

    async def ahandler(_request):
        return result

    out = asyncio.run(middleware.awrap_tool_call(request, ahandler)) if is_async else middleware.wrap_tool_call(request, lambda _r: result)
    return dump(out) if isinstance(out, ToolMessage) else {k: [dump(m) for m in v] if k == "messages" else v for k, v in out.update.items()}


def validation(middleware, name, args):
    """What a model is told about arguments that do not fit, from pydantic there and from Blood itself here."""
    tool = next(t for t in middleware.tools if t.name == name)
    if os.environ["SIDE"] == "upstream":
        from pydantic import ValidationError

        try:
            tool.args_schema.model_validate(args)
        except ValidationError as error:
            return "\n".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        return None
    try:
        middleware._ask("check_args", tool=name, args=args)
    except Exception as error:  # noqa: BLE001
        return str(error)
    return None


def definitions():
    """The tools as a model API gets them."""
    if os.environ["SIDE"] == "blood":
        from deepagents import _blood

        agent = _blood.call("graph.create_deep_agent", model=None, tools=[], middleware=[], channels=[], video=True)
        return [json.loads(t["definition"]) for t in agent["tools"] if t["name"] != "task"]
    from langchain_core.utils.function_calling import convert_to_openai_tool

    from deepagents.middleware.filesystem import FilesystemMiddleware

    return [convert_to_openai_tool(t) for t in FilesystemMiddleware().tools]


def child(rounds):
    # Unset, `FILES` is the current directory, and `clear` deletes it.
    if not os.environ.get("CHECK_FILES"):
        sys.exit("check_filesystem: --child needs CHECK_FILES, a folder it may delete")
    # ripgrep lists files in the order its threads finish. With one processor it uses one thread.
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    out = [("definitions", definitions())]
    for seed in range(rounds):
        rng = random.Random(seed)
        make_files(rng)
        for at, middleware in enumerate(middlewares(rng)):
            tools = {t.name: t for t in middleware.tools}
            out.append((f"{seed}.{at} tools", [(t.name, t.description, t.tool_call_schema.model_json_schema()) for t in middleware.tools]))
            for step in range(12):
                name, args = tool_call(rng)
                is_async = rng.random() < 0.3
                if step == 0 and "ls" in tools:
                    # A file next to a link to itself: the backend has entries and an error.
                    name, args = "ls", {"path": "/loop"}
                run = lambda: asyncio.run(tools[name].coroutine(runtime=runtime(), **args)) if is_async else tools[name].func(runtime=runtime(), **args)  # noqa: B023, E731
                answer = attempt(lambda: dump(run()))  # noqa: B023
                out.append((f"{seed}.{at}.{step} {name} {args}", answer))
            for step in range(8):
                name, args = bad_args(rng)
                out.append((f"{seed}.{at}.{step} check {name} {args}", validation(middleware, name, args)))
            for step in range(4):
                is_async = rng.random() < 0.3
                out.append((f"{seed}.{at}.{step} model", model_call(middleware, rng, is_async=is_async, refuse=rng.random() < 0.3)))
                out.append((f"{seed}.{at}.{step} stored", stored()))
                out.append((f"{seed}.{at}.{step} wrap", attempt(lambda: tool_wrap(middleware, rng, is_async=is_async))))  # noqa: B023
        out.append((f"{seed} files", sorted(str(p.relative_to(FILES)) for p in FILES.rglob("*"))))
    print(json.dumps(out))


def main():
    rounds = sys.argv[1] if len(sys.argv) > 1 else "25"
    answers = {}
    with tempfile.TemporaryDirectory(prefix="deepagents-check-filesystem-") as folder:
        for side, path in SIDES.items():
            env = {**os.environ, "PYTHONPATH": str(path), "SIDE": side, "PYTHONHASHSEED": "0", "CHECK_FILES": f"{folder}/files"}
            done = subprocess.run([sys.executable, __file__, "--child", rounds], env=env, check=True, stdout=subprocess.PIPE, text=True)
            answers[side] = json.loads(UUID.sub("<uuid>", done.stdout.splitlines()[-1]))
    different = 0
    for (label, theirs), (_, ours) in zip(answers["upstream"], answers["blood"], strict=True):
        if theirs != ours:
            different += 1
            if different <= 12:
                pair = [json.dumps(x, ensure_ascii=False) for x in (theirs, ours)]
                at = max(0, len(os.path.commonprefix(pair)) - 80)
                print(f"{label[:300]}\n  upstream ...{pair[0][at:at + 240]}\n  blood    ...{pair[1][at:at + 240]}")
    print(f"filesystem: {len(answers['blood'])} answers, {different} different")
    return int(bool(different))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(int(sys.argv[2]))
    else:
        sys.exit(main())
