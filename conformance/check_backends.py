"""`deepagents run` with a `CONFIG_FILE` against upstream Python with the same backend, store and permission rules: both must
send the same requests, answer the same, and leave the same files on disk and in the store."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import check_run  # Puts upstream on the path and switches off what is not ported.
import report
import sides
from check_run import REPO, call, calls
from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, LocalShellBackend, StateBackend, StoreBackend
from deepagents.middleware.permissions import FilesystemPermission
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def place(spec: dict, root: Path):
    """The upstream backend for a `backend` entry."""
    match spec["type"]:
        case "disk":
            return FilesystemBackend(root_dir=spec.get("root", root), virtual_mode=True)
        case "state":
            return StateBackend()
        case "store":
            return StoreBackend(namespace=lambda _rt, names=tuple(spec["namespace"]): names)
        case _:
            return CompositeBackend(default=place(spec["default"], root), routes={prefix: place(to, root) for prefix, to in spec["routes"].items()})


def python(root: Path, url: str, config: dict, env: dict, processes: list) -> tuple[list, dict]:
    store, out = InMemoryStore(), []
    for steps in processes:
        model = ChatOpenAI(model="gpt-4.1-mini", base_url=url, api_key="fake")
        if window := env.get("CONTEXT_WINDOW"):
            model.profile = {**model.profile, "max_input_tokens": int(window)}
        backend = place(config.get("backend", {"type": "disk"}), root)
        if env.get("EXECUTE") == "1":
            shell = LocalShellBackend(root_dir=root, virtual_mode=True, inherit_env=True)
            if isinstance(backend, CompositeBackend):
                backend.default = shell
            else:
                backend = shell
        rules = [FilesystemPermission(**rule) for rule in config.get("permissions", [])]
        try:
            agent = create_deep_agent(model=model, backend=backend, store=store, permissions=rules or None, checkpointer=InMemorySaver(),
                                      memory=env["MEMORY"].split(":") if "MEMORY" in env else None,
                                      skills=env["SKILLS"].split(":") if "SKILLS" in env else None)
            for step in steps:
                value = Command(resume=step["resume"]) if "resume" in step else {"messages": [{"role": "user", "content": step["say"]}]}
                state = agent.invoke(value, {"configurable": {"thread_id": "main"}})
                asked = [i.value for i in state.get("__interrupt__", ())]
                out.append({"answer": None, "asked": asked} if asked else {"answer": state["messages"][-1].text, "asked": []})
        except Exception as error:  # noqa: BLE001
            out.append({"failed": type(error).__name__})
    kept = {(*item.namespace, item.key): (item.value["content"], item.value["encoding"]) for item in store.search((), limit=100_000)}
    return out, kept


def kept_in(db: Path) -> dict:
    if not db.exists():
        return {}
    with sqlite3.connect(db) as open_db:
        rows = open_db.execute("SELECT n.name, i.key, i.value FROM store_items i JOIN store_namespaces n ON n.id = i.namespace").fetchall()
    return {(*json.loads(name), key): (json.loads(value)["content"], json.loads(value)["encoding"]) for name, key, value in rows}


def blood(root: Path, url: str, config: dict, env: dict, processes: list) -> tuple[list, dict]:
    db, out = root.parent / "store.db", []
    if len(processes) > 1 or config.pop("sqlite", False):
        config["store"] = {"path": str(db)}
    file = root.parent / "config.json"
    file.write_text(json.dumps(config))
    env = {**os.environ, "ROOT": str(root), "URL": f"{url}/chat/completions", "CONFIG_FILE": str(file), "THREAD": "1", **env}
    for steps in processes:
        done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, input="".join(json.dumps(step) + "\n" for step in steps),
                              capture_output=True, text=True, timeout=120)
        for line in done.stdout.splitlines():
            said = json.loads(line)
            out.append({"answer": said["answer"], "asked": [i["value"] for i in said.get("interrupts", [])]})
        if done.returncode:
            assert done.returncode == 1 and done.stderr.startswith("deepagents: "), done
            out.append({"failed": done.stderr.split(": ")[1]})
    return out, kept_in(db) if "store" in config else None


def observe(side, config: dict, env: dict, replies: list, processes: list) -> dict:
    model = check_run.serve(replies)
    model.handle_error = lambda *args: None
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        root, other = base / "root", base / "other"
        root.mkdir()
        other.mkdir()
        (root / "a.txt").write_text("one\ntwo\nthree\n")
        (root / "big.txt").write_text("".join(f"line {i} of a long file that fills the window\n" for i in range(3000)))
        (other / "b.txt").write_text("I like tea.\n")
        config = json.loads(json.dumps(config).replace("$OTHER", str(other)))
        said, kept = side(root, model.url, config, env, processes)
        model.shutdown()
        model.server_close()
        files = {UUID.sub("ID", str(p.relative_to(base))): p.read_bytes() for p in [*root.rglob("*"), *other.rglob("*")] if p.is_file()}
        requests = json.loads(UUID.sub("ID", sides.steady(json.dumps([entry["request"] for entry in model.log]))).replace(tmp, "<tmp>"))
    return {"said": said, "kept": kept, "files": files, "requests": requests}


STATE, DISK, OTHER = {"type": "state"}, {"type": "disk"}, {"type": "disk", "root": "$OTHER"}
MEMORIES = {"type": "store", "namespace": ["memories"]}


def composite(default: dict, **routes: dict) -> dict:
    return {"type": "composite", "default": default, "routes": {f"/{name}/": to for name, to in routes.items()}}


def tool(name: str, **arguments: object) -> dict:
    return calls(call(name, arguments))


def work(*under: str) -> list:
    """Every file tool, on files below each of `under`, and searches from the root."""
    replies = []
    for folder in under:
        path = f"{folder}/n.txt"
        replies += [
            tool("write_file", file_path=path, content="alpha\nbeta é\n"), tool("write_file", file_path=f"{folder}/deep/m.md", content="beta"),
            tool("edit_file", file_path=path, old_string="alpha", new_string="gamma"), tool("edit_file", file_path=path, old_string="zz", new_string="y"),
            tool("read_file", file_path=path), tool("read_file", file_path=path, offset=1, limit=1), tool("read_file", file_path=f"{folder}/none"),
            tool("ls", path=folder or "/"), tool("delete", file_path=f"{folder}/deep"), tool("read_file", file_path=f"{folder}/deep/m.md"),
        ]
    replies += [tool("ls", path="/"), tool("grep", pattern="beta"), tool("grep", pattern="beta", output_mode="content"), tool("glob", pattern="**/*"),
                tool("delete", file_path="/nothing"), {"content": "done"}]
    return replies


ONCE = [[{"say": "go"}]]
TWICE_SAID = [[{"say": "go"}, {"say": "again"}]]
APPROVE, REJECT = {"resume": {"decisions": [{"type": "approve"}]}}, {"resume": {"decisions": [{"type": "reject", "message": "no"}]}}
PERMITTED = composite(STATE, memories=MEMORIES, notes=OTHER)
PERMITTED_BARE = composite(STATE, memories=MEMORIES)


def rule(mode: str, operations: list, *paths: str) -> dict:
    return {"operations": operations, "paths": list(paths), "mode": mode}


DENY = [rule("deny", ["write"], "/memories/n.txt", "/**/deep/**"), rule("deny", ["read"], "/notes/**")]
ASK = [rule("interrupt", ["write"], "/memories/**"), rule("interrupt", ["read"], "/notes/**")]
DELEGATE = tool("task", description="look", subagent_type="general-purpose")
BIG_GREP = tool("grep", pattern="line", path="/big.txt", output_mode="content")
READS = [tool("read_file", file_path="/big.txt", offset=n, limit=100) for n in (0, 100, 200, 300, 400)]

# name: (config, environment, replies, processes)
CASES: dict[str, tuple] = {
    "state": ({"backend": STATE}, {}, work(""), ONCE),
    "state over turns": ({"backend": STATE}, {}, [tool("write_file", file_path="/k", content="v"), {"content": "a"}, tool("read_file", file_path="/k")], TWICE_SAID),
    "store": ({"backend": MEMORIES}, {}, work(""), ONCE),
    "store in a file": ({"backend": MEMORIES, "sqlite": True}, {}, work(""), ONCE),
    "disk": ({"backend": OTHER}, {}, work(""), ONCE),
    "state with a store and a disk route": ({"backend": PERMITTED}, {}, work("", "/memories", "/notes"), ONCE),
    "the same with a store in a file": ({"backend": PERMITTED, "sqlite": True}, {}, work("", "/memories", "/notes"), ONCE),
    "disk with a store and a state route": ({"backend": composite(DISK, memories=MEMORIES, tmp=STATE)}, {}, work("", "/memories", "/tmp"), ONCE),
    "store with a store below": ({"backend": composite({"type": "store", "namespace": ["a"]}, b={"type": "store", "namespace": ["a", "b"]})}, {}, work("", "/b"), ONCE),
    "a longer route inside a route": ({"backend": {"type": "composite", "default": DISK, "routes": {"/m/": MEMORIES, "/m/s/": STATE}}}, {}, work("/m", "/m/s"), ONCE),
    "composite without routes": ({"backend": composite(STATE)}, {}, work(""), ONCE),
    "a period in a namespace does not read": ({"backend": {"type": "store", "namespace": ["a.b"]}}, {}, [tool("ls", path="/")], ONCE),
    "a root a store keeps for itself": ({"backend": {"type": "store", "namespace": ["langgraph"]}}, {}, [tool("ls", path="/"), tool("write_file", file_path="/x", content="y")], ONCE),
    "a period in a namespace does not write": ({"backend": {"type": "store", "namespace": ["a.b"]}}, {}, [tool("write_file", file_path="/x", content="y")], ONCE),
    "a subagent writes state": ({"backend": PERMITTED}, {}, [DELEGATE, tool("write_file", file_path="/sub", content="z"), tool("write_file", file_path="/memories/sub", content="z"), {"content": "ok"}, tool("ls", path="/"), tool("read_file", file_path="/sub")], ONCE),
    "denied on a composite": ({"backend": PERMITTED, "permissions": DENY}, {}, work("", "/memories", "/notes"), ONCE),
    "denied on state": ({"backend": STATE, "permissions": DENY}, {}, work("", "/memories"), ONCE),
    "denied on disk": ({"permissions": [rule("deny", ["write", "read"], "/a.txt")]}, {}, [tool("read_file", file_path="/a.txt"), tool("ls", path="/"), tool("grep", pattern="two"), tool("delete", file_path="/a.txt")], ONCE),
    "allowed before denied": ({"backend": STATE, "permissions": [rule("allow", ["write"], "/ok/**"), rule("deny", ["write"], "/**")]}, {}, work("/ok", "/no"), ONCE),
    "denied in a subagent": ({"backend": PERMITTED, "permissions": DENY}, {}, [DELEGATE, tool("write_file", file_path="/memories/n.txt", content="z"), {"content": "ok"}], ONCE),
    "asked and approved": ({"backend": PERMITTED, "permissions": ASK}, {}, [tool("write_file", file_path="/memories/q", content="v"), tool("read_file", file_path="/memories/q"), tool("ls", path="/notes"), {"content": "end"}], [[{"say": "go"}, APPROVE, APPROVE]]),
    "asked and rejected": ({"backend": PERMITTED, "permissions": ASK}, {}, [tool("write_file", file_path="/memories/q", content="v"), tool("grep", pattern="tea"), {"content": "end"}], [[{"say": "go"}, REJECT, REJECT]]),
    "asked on state": ({"backend": STATE, "permissions": [rule("interrupt", ["write"], "/s")]}, {}, [tool("write_file", file_path="/s", content="v"), tool("write_file", file_path="/t", content="v"), tool("read_file", file_path="/s")], [[{"say": "go"}, APPROVE]]),
    "asked in a subagent": ({"backend": PERMITTED, "permissions": ASK}, {}, [DELEGATE, tool("write_file", file_path="/memories/q", content="v"), {"content": "ok"}], [[{"say": "go"}, APPROVE]]),
    "a long result in state": ({"backend": composite(STATE, disk=DISK)}, {}, [tool("grep", pattern="line", path="/disk/big.txt", output_mode="content"), tool("ls", path="/large_tool_results"), {"content": "done"}], ONCE),
    "a long result in the store": ({"backend": composite(DISK, large_tool_results=MEMORIES)}, {}, [BIG_GREP, tool("ls", path="/large_tool_results"), {"content": "done"}], ONCE),
    "a long message in a composite": ({"backend": composite(STATE, memories=MEMORIES)}, {}, [tool("ls", path="/"), {"content": "done"}], [[{"say": "word " * 60_000}]]),
    "summaries in state": ({"backend": composite(STATE, disk=DISK)}, {"CONTEXT_WINDOW": "9000"}, [tool("read_file", file_path="/disk/big.txt", offset=n, limit=100) for n in (0, 100, 200, 300, 400)] + [tool("ls", path="/conversation_history")], ONCE),
    "summaries in plain state": ({"backend": STATE}, {"CONTEXT_WINDOW": "9000"}, [tool("write_file", file_path="/big", content="row of text\n" * 900), *[tool("read_file", file_path="/big", offset=n, limit=100) for n in (0, 100, 200, 300, 400)]], ONCE),
    "summaries in the store": ({"backend": composite(DISK, conversation_history=MEMORIES)}, {"CONTEXT_WINDOW": "9000"}, READS + [tool("ls", path="/conversation_history")], ONCE),
    "memory from a route on disk": ({"backend": composite(STATE, notes=OTHER)}, {"MEMORY": "/notes/b.txt"}, [{"content": "one"}], ONCE),
    "memory and skills a later process finds": ({"backend": composite(STATE, memories=MEMORIES)}, {"MEMORY": "/memories/AGENTS.md", "SKILLS": "/memories/skills"}, [
        tool("write_file", file_path="/memories/AGENTS.md", content="Likes tea."),
        tool("write_file", file_path="/memories/skills/brew/SKILL.md", content="---\nname: brew\ndescription: makes tea\n---\nBoil."),
        {"content": "kept"}, tool("read_file", file_path="/memories/AGENTS.md"), {"content": "read"},
    ], [[{"say": "go"}], [{"say": "again"}]]),
    "a shell beside a store": ({"backend": composite(DISK, memories=MEMORIES)}, {"EXECUTE": "1"}, [tool("execute", command="cat a.txt"), tool("write_file", file_path="/memories/x", content="y"), tool("ls", path="/"), {"content": "done"}], ONCE),
    "a shell with rules under a route": ({"backend": composite(DISK, memories=MEMORIES), "permissions": [rule("deny", ["write"], "/memories/**")]}, {"EXECUTE": "1"}, [tool("write_file", file_path="/memories/x", content="y"), {"content": "done"}], ONCE),
    "a shell refuses rules outside routes": ({"backend": composite(DISK, memories=MEMORIES), "permissions": [rule("deny", ["write"], "/a.txt")]}, {"EXECUTE": "1"}, [{"content": "done"}], ONCE),
}


def check_refused() -> None:
    """Files that make no backend are refused before any request."""
    wrong = [
        "[", "[]", '{"permisions": []}', '{"backend": "disk"}', '{"backend": {"type": "s3"}}', '{"backend": {"type": "state", "root": "/"}}',
        '{"backend": {"type": "store"}}', '{"backend": {"type": "store", "namespace": []}}', '{"backend": {"type": "store", "namespace": ["a*"]}}',
        '{"backend": {"type": "composite", "default": {"type": "state"}}}',
        '{"backend": {"type": "composite", "default": {"type": "state"}, "routes": {"x/": {"type": "state"}}}}',
        '{"backend": {"type": "composite", "default": {"type": "state"}, "routes": {"/x/": {"type": "composite"}}}}',
        '{"store": {}}', '{"permissions": [], "permissions": []}',
        '{"permissions": [{"operations": ["write"], "paths": ["/a"], "mode": "deny", "mode": "allow"}]}',
        '{"backend": {"type": "composite", "default": {"type": "state"}, "routes": {"/x/": {"type": "state"}, "/x/": {"type": "state"}}}}',
        '{"permissions": [{"operations": ["write"], "paths": ["/a"], "mode": null}, {"operations": ["write"], "paths": ["/a"], "mode": "deny"}]}',
        '{"permissions": [{"operations": null, "paths": ["/a"]}]}', '{"permissions": [{"operations": ["read"], "paths": null}]}',
        '{"permissions": {}}', '{"permissions": [{"paths": ["/a"]}]}', '{"permissions": [{"operations": ["read"], "paths": ["a"]}]}',
        '{"permissions": [{"operations": ["read"], "paths": ["/a"], "mode": "forbid"}]}', '{"permissions": [{"operations": [], "paths": ["/a"]}]}',
        '{"permissions": [{"operations": ["read"], "paths": ["/a"], "mode": "interrupt"}]}',
    ]
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp, "config.json")
        env = {**os.environ, "ROOT": tmp, "URL": "http://127.0.0.1:1/v1/chat/completions", "CONFIG_FILE": str(file)}
        env.pop("THREAD", None)
        for text in wrong:
            file.write_text(text)
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, capture_output=True, text=True, timeout=60)
            assert done.returncode == 2 and done.stderr.startswith("deepagents: ") and not done.stdout, (text, done)


def check_kept_thread() -> None:
    """A later process finds the state's files and the question a permission rule asked, in the checkpoint file."""
    model = check_run.serve([tool("write_file", file_path="/kept", content="v"), tool("write_file", file_path="/memories/q", content="w"),
                             tool("read_file", file_path="/kept"), {"content": "end"}])
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp, "config.json")
        file.write_text(json.dumps({"backend": PERMITTED_BARE, "store": {"path": f"{tmp}/threads.db"}, "permissions": ASK[:1]}))
        env = {**os.environ, "ROOT": tmp, "URL": f"{model.url}/chat/completions", "CONFIG_FILE": str(file), "THREAD": "1", "CHECKPOINTS": f"{tmp}/threads.db"}
        said = []
        for step in ({"say": "go"}, APPROVE):
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, input=json.dumps(step) + "\n", capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done
            said.append(json.loads(done.stdout))
        assert said[0]["answer"] is None and said[1] == {"answer": "end"}, said
        assert kept_in(Path(tmp, "threads.db")) == {("memories", "/q"): ("w", "utf-8")}
        assert model.log[-1]["request"]["messages"][-1]["content"].endswith("v"), model.log[-1]
    model.shutdown()
    model.server_close()


def check_foreign_tables() -> None:
    """A file whose `store_items` is someone else's is refused before any request."""
    with tempfile.TemporaryDirectory() as tmp:
        for i, statement in enumerate(("CREATE TABLE store_items (thread_id TEXT)", "CREATE VIEW store_namespaces AS SELECT 1 AS id")):
            db, file = Path(tmp, f"{i}.db"), Path(tmp, "config.json")
            with sqlite3.connect(db) as open_db:
                open_db.execute(statement)
            file.write_text(json.dumps({"backend": MEMORIES, "store": {"path": str(db)}}))
            env = {**os.environ, "ROOT": tmp, "URL": "http://127.0.0.1:1/v1/chat/completions", "CONFIG_FILE": str(file)}
            done = subprocess.run([str(REPO / "deepagents"), "run"], env=env, capture_output=True, text=True, timeout=60)
            assert done.returncode == 1 and "OperationalError: store database" in done.stderr, done


def check_killed_delete() -> None:
    """A directory delete that is killed leaves all of its files or none."""
    total, left = 1500, []
    with tempfile.TemporaryDirectory() as tmp:
        db, file = Path(tmp, "store.db"), Path(tmp, "config.json")
        file.write_text(json.dumps({"backend": MEMORIES, "store": {"path": str(db)}}))
        whole = 1.0
        # One run makes the tables, one is timed, and the rest are killed somewhere along that time.
        for delay in (None, "timed", *[part / 16 for part in range(1, 18)]):
            model = check_run.serve([tool("read_file", file_path="/d/none")] if delay is None else [tool("delete", file_path="/d")])
            env = {**os.environ, "ROOT": tmp, "URL": f"{model.url}/chat/completions", "CONFIG_FILE": str(file)}
            if delay is None:  # Makes the tables.
                subprocess.run([str(REPO / "deepagents"), "run"], env=env, check=True, capture_output=True, timeout=60)
            else:
                with sqlite3.connect(db) as open_db:
                    open_db.execute("DELETE FROM store_items")
                    shelf = open_db.execute("SELECT id FROM store_namespaces").fetchone()[0]
                    open_db.executemany("INSERT INTO store_items (namespace, key, value) VALUES (?, ?, ?)",
                                        [(shelf, f"/d/{i}", '{"content": "x", "encoding": "utf-8"}') for i in range(total)])
                program = subprocess.Popen([str(REPO / "deepagents"), "run"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                until = time.monotonic() + 30
                while not model.log:
                    assert time.monotonic() < until, "no request"
                    time.sleep(0.001)
                if delay == "timed":
                    started = time.monotonic()
                    program.wait(60)
                    whole = time.monotonic() - started
                else:
                    time.sleep(delay * whole)
                    program.kill()
                    program.wait(10)
                with sqlite3.connect(db) as open_db:
                    left.append(open_db.execute("SELECT count(*) FROM store_items").fetchone()[0])
            model.shutdown()
            model.server_close()
    assert set(left) <= {0, total} and 0 in left, f"a delete was left half done: {left}"


def main() -> int:
    check_refused()
    check_kept_thread()
    check_foreign_tables()
    check_killed_delete()
    bad = 0
    for name, (config, env, replies, processes) in CASES.items():
        want, got = (observe(side, config, env, replies, processes) for side in (python, blood))
        where = report.divergence(want["requests"], got["requests"])
        for key in ("said", "files", "kept"):
            if not (key == "kept" and got[key] is None) and want[key] != got[key]:
                where = where or f"{key}: Python {want[key]!r}, Blood {got[key]!r}"
        if where:
            bad += 1
            print(f"FAIL {name}: {where[:700]}")
    print(f"run with backends: {len(CASES) - bad} of {len(CASES)} conversations are the same")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
