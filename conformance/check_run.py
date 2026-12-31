"""`deepagents run` against upstream Python on conversations the end-to-end tasks do not have: both must send the same
requests, leave the same files and end the same way."""

import json
import os
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "conformance"), str(REPO / "conformance/scripted"), str(REPO / ".upstream/repo/libs/deepagents")]

import report  # noqa: E402
from deepagents import create_deep_agent  # noqa: E402
from deepagents.backends import FilesystemBackend  # noqa: E402
from deepagents.middleware import filesystem  # noqa: E402
from fake_model import server  # noqa: E402
from langchain.agents.middleware import TodoListMiddleware  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402

# Reading videos is not ported, so upstream runs as without its optional packages.
filesystem.video_dependencies_available = lambda: False

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452")
TODO = {"content": "it's \"one\" é\n", "status": "pending"}


def call(name: str, arguments: object, call_id: str | None = "c") -> dict:
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": text}}


def calls(*items: dict) -> dict:
    return {"content": None, "tool_calls": [{**item, "id": f"{item['id']}{i}"} for i, item in enumerate(items)]}


def outside(name: str, **arguments: object) -> list:
    return [calls(call(name, arguments))]


# name: (environment, replies); a reply is a message, or a status and a body. The last one repeats.
CASES: dict[str, tuple[dict, list]] = {
    "text blocks and escapes": ({}, [calls(call("write_file", {"file_path": "/é 😀.txt", "content": "\u007f\u0001\t/\\\"é"})), calls(call("ls", {"path": "/"}))]),
    "arguments that are not JSON": ({}, [calls(call("ls", '{"path": '), call("ls", {"path": "/"}))]),
    "arguments cut off": ({}, [calls(call("write_file", '{"file_path": "/cut.txt", "content": "line\\nhal')), calls(call("ls", "[]"), call("ls", "7"), call("ls", "null"))]),
    "no arguments": ({}, [calls(call("ls", ""), call("ls", "{}"), call("glob", {"pattern": 5}))]),
    "a tool that does not exist": ({}, [calls(call("fly", {"to": "x"}))]),
    "text next to calls": ({}, [{"content": "I will look.", "tool_calls": [call("ls", {"path": "/"})]}]),
    "numbers as the model wrote them": ({}, [calls(call("read_file", '{"file_path":"/a.txt","offset":1.0,"limit":2}'))]),
    "an image and a document": ({}, [calls(call("read_file", {"file_path": "/dot.png"}), call("read_file", {"file_path": "/doc.pdf"}))]),
    "a refused image": ({}, [calls(call("read_file", {"file_path": "/dot.png"})), (400, {"error": {"message": "no images"}}), {"content": "ok"}]),
    "todos": ({"TODOS": "1"}, [calls(call("write_todos", {"todos": [{**TODO, "extra": 1}]})), calls(call("write_todos", {"todos": []}))]),
    "two todo lists at once": ({"TODOS": "1"}, [calls(call("write_todos", {"todos": [TODO]}), call("write_todos", {"todos": []}), call("ls", {"path": "/"}))]),
    "wrong todos": ({"TODOS": "1"}, [
        calls(call("write_todos", {})), calls(call("write_todos", {"todos": "x"})),
        calls(call("write_todos", {"todos": [3, {"content": 1, "status": "no"}, {"content": "a"}]})),
    ]),
    "a subagent without todos": ({"TODOS": "1"}, [calls(call("task", {"description": "look", "subagent_type": "general-purpose"})), {"content": "seen  \n"}]),
    "a subagent that does not exist": ({}, [calls(call("task", {"description": "look", "subagent_type": "nobody"}))]),
    "a refusal": ({}, [{"content": None, "refusal": "I cannot do that."}]),
    "a server error": ({}, [(500, {"error": {"message": "broken"}})]),
    "a key that is refused": ({}, [(401, {"error": {"message": "who?"}})]),
    "a dotted path": ({}, outside("read_file", file_path="/../secret.txt")),
    "listing past the root": ({}, outside("ls", path="/../")),
    "a link to a file outside": ({}, outside("read_file", file_path="/out/secret.txt")),
    "writing through a link": ({}, outside("write_file", file_path="/dangling", content="x")),
    "writing under a link": ({}, outside("write_file", file_path="/out/made.txt", content="x")),
    "editing through a link": ({}, outside("edit_file", file_path="/out/secret.txt", old_string="marker", new_string="x")),
    "deleting through a link": ({}, outside("delete", file_path="/out/secret.txt")),
    "listing a link": ({}, outside("ls", path="/out")),
    "searching past a link": ({}, [calls(call("grep", {"pattern": "marker"}), call("glob", {"pattern": "**/*"}), call("ls", {"path": "/"}), call("grep", {"pattern": "marker", "path": "/out"}), call("glob", {"pattern": "*", "path": "/out"}))]),
}


def serve(replies: list) -> server.Model:
    model = server.start()
    left = [*replies]

    def respond(request: dict) -> tuple[int, dict]:
        reply = left.pop(0) if left else {"content": "finished"}
        if isinstance(reply, tuple):
            return reply
        choice = {"index": 0, "message": {"role": "assistant", **reply}, "finish_reason": "stop"}
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        return 200, {"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [choice], "usage": usage}

    model.respond = respond
    return model


def python(root: Path, url: str, env: dict) -> str | None:
    model = ChatOpenAI(model="gpt-4.1-mini", base_url=url, api_key="fake", streaming=env.get("STREAM") == "1")
    extra = [TodoListMiddleware()] if env.get("TODOS") == "1" else []
    agent = create_deep_agent(model=model, backend=FilesystemBackend(root_dir=root, virtual_mode=True), middleware=extra)
    try:
        return agent.invoke({"messages": [{"role": "user", "content": "go"}]})["messages"][-1].text
    except Exception:  # noqa: BLE001
        return None


def blood(root: Path, url: str, env: dict) -> str | None:
    env = {**os.environ, "ROOT": str(root), "URL": f"{url}/chat/completions", "PROMPT": "go", **env}
    done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == (0 if done.stdout else 1), done
    assert done.stdout or done.stderr.startswith("deepagents: "), done
    return done.stdout.removeprefix("RESULT ").removesuffix("\n") if done.stdout else None


def observe(side, env: dict, replies: list) -> dict:
    model = serve(replies)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        root = base / "root"
        root.mkdir()
        (base / "secret.txt").write_text("marker")
        (root / "a.txt").write_text("one\ntwo\nthree\n")
        (root / "dot.png").write_bytes(PNG)
        (root / "doc.pdf").write_bytes(b"%PDF-1.4")
        (root / "out").symlink_to(base)
        (root / "dangling").symlink_to(base / "made.txt")
        answer = side(root, model.url, env)
        model.shutdown()
        model.server_close()
        files = {str(p.relative_to(base)): p.read_bytes() for p in base.rglob("*") if p.is_file()}
        requests = json.loads(json.dumps([entry["request"] for entry in model.log]).replace(tmp, "<tmp>"))
    assert files["secret.txt"] == b"marker", "a file outside the root changed"
    assert "made.txt" not in files, "a file outside the root was made"
    return {"answer": answer, "files": files, "requests": requests}


def main() -> int:
    bad = 0
    for name, (env, replies) in CASES.items():
        for stream in ({}, {"STREAM": "1"}):
            want, got = (observe(side, {**env, **stream}, replies) for side in (python, blood))
            where = report.divergence(want["requests"], got["requests"])
            for key in ("answer", "files"):
                if want[key] != got[key]:
                    where = where or f"{key}: Python {want[key]!r}, Blood {got[key]!r}"
            if where:
                bad += 1
                print(f"FAIL {name}{' (stream)' if stream else ''}: {where}")
    print(f"run: {2 * len(CASES) - bad} of {2 * len(CASES)} conversations are the same")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
