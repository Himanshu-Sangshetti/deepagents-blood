#!/usr/bin/env python3
"""Compare `deepagents run` with upstream Python on random conversations: every tool, odd arguments and files, subagents,
questions and answers. Both sides must send the same requests, answer alike and leave the same files.

    fuzz_run.py [--runs N] [--seed N] [--only SEED]     (needs the conformance venv)

A conversation is made from its seed alone. The model's reply is made from the seed and the conversation it is asked
about, so parallel subagents get the same replies whatever their order.
"""

import argparse
import collections
import hashlib
import json
import logging
import multiprocessing
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path

import check_run
import report
import sides
from check_run import SMALL, YES, call, serve
from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend, LocalShellBackend
from deepagents.backends import filesystem
from langchain.agents.middleware import TodoListMiddleware
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

REPO = Path(__file__).resolve().parents[1]
listed = filesystem._list_directory
# A search visits files in the order the disk lists them, which differs between two folders. Blood sorts them.
filesystem._list_directory = lambda path: sorted(listed(path), key=lambda entry: entry.name)
WORDS = [
    "one", "two", "alpha", "Beta", "foo()", "x = 1", "\tindented", "", " ", "é", "日本語", "😀", "👩‍👩‍👧", "e\u0301", "\u2028", "\x0b", "\x0c", "\x1c", "\x85", "\u00a0",
    "\r", "\x00", "\x7f", "\x1b[31m", "\\", "\\n", '"', "'", "`", "$HOME", "${x}", "%s", "{}", "{name}", "<b>", "&amp;", "[a]", "*", "^$", ".*", "\ufeff", "\u200b",
    "\u202e", "ß", "İ", "\U0010ffff", "\ufffd", "\ufffe", "z" * 300,
]  # fmt: skip
FOLDERS = ["", "", "", "src", "src/deep/er", "a b", "日本", ".hidden", "[x]", "empty.d"]
STEMS = ["a", "b", "main", "Über", "e\u0301", "sp ace", "[x]", "st*r", "q?", ".dot", "-dash", "~tilde", "$var", "new\nline", "quo'te", "b\\s", "{a,b}", "😀", "x" * 120]
ENDINGS = ["", ".txt", ".py", ".md", ".TXT", ".json", ".ipynb", ".csv", ".svg", ".html", ".tar.gz", ".PNG", ".jpg", ".gif", ".webp", ".pdf", ".mp3", ".wav", ".mp4", ".pptx", ".bin", ".heic", "."]
BYTES = [
    b"\xff\xfe\x00", b"\x00" * 50, b"\x89PNG\r\n\x1a\n" + bytes(range(256)), b"\xef\xbb\xbfbom\nsecond\n", "utf sixteen\n".encode("utf-16"), "caf\xe9\n".encode("latin-1"),
    b"\xed\xa0\x80\n", b"\xc0\xaf", b"ok\n" * 3000 + b"\xff", b"\xf4\x90\x80\x80", b"", b"\n", b"\n\n\n", b"\r\n\r\n", b"no end", b"%PDF-1.4\n\xff", b"GIF89a", b"a\rb\rc", b"a\n\rb", b"\xe2\x82",
]  # fmt: skip
ODD_PATHS = [
    "", "/", ".", "..", "/..", "/../x", "/a/../b", "a.txt", "./a.txt", "//a.txt", "/./a.txt", "/a.txt/", "/a.txt/x", "~", "~/x", "/~", "/none", "/none/deep", " ", "/ ", "\n", "/a\x00b",
    "C:\\x", "C:/x", "/out", "/out/secret.txt", "/dangling", "/loop", "/loop/x", "/inside", "/inside/a.txt", "/to-a", "/dir", "\\a.txt", "/%2e%2e/x", "/" + "n" * 300, "/" + "d/" * 60 + "f",
    "/conversation_history", "/large_tool_results", "/a.txt\n", "/locked.txt", "/locked", "/...", "/..a", "/a..b", "/tmp", "/etc/passwd", "file:///a.txt", "/src/", "/src//", "/SRC",
]  # fmt: skip
GLOBS = [
    "*", "**", "**/*", "*.py", "**/*.py", "/*.txt", "/**", "src/*", "src/**/*.py", "*.{py,md}", "[ab]*", "[!a]*", "?", "??", ".*", "**/.*", "", " ", "/", "..", "../*", "/../*", "[", "]", "{", "{a,b}*", "a.txt",
    "/a.txt", "*é*", "*\u0301*", "**/", "*/", "*/*", "***", "**a", "a**", "\\*", "\\[x\\]*", "[[]x]*", "[x]/*", "./*", "~/*", "*\n*", "!*.py", "*.PNG", "*.png", "src", "/src", "{1..3}", "\x00", "**/**/**", "x" * 120 + "*",
]  # fmt: skip
SHELL = [
    "ls -A", "cat a.txt", "echo hi", "echo é😀", "printf 'a\\0b'", "printf '\\377\\376'", "printf 'no end'", "printf '\\n\\n'", "printf 'a\\r\\nb\\r'", "exit 7", "false", "echo e >&2", "echo o; echo e >&2; exit 2",
    "echo made > made.txt", "mkdir -p src/new && echo x > src/new/f", "rm -f a.txt", "nosuchcommand", "echo 'unclosed", "", " ", "\n", "cat", "read x; echo got:$x", "kill -9 $$", "kill -15 $$", "seq 1 30000", "head -c 200000 /dev/zero",
    "head -c 150000 /dev/zero | tr '\\0' x", "echo a\\\\nb", "printf '%s' \"$0\"", "cd src 2>/dev/null; echo $?", "yes | head -n 60000", "sleep 0.05; echo late", "echo out; exec 1>&-; echo gone", "printf ' lead\\n trail \\n'", "(sleep 0.05; echo child) &",
    "printf '\\033[1mbold'", "printf '\\342\\202'", "echo 1 >&2; echo 2; echo 3 >&2", "printf 'x' >&2", "printf '\\n' >&2", "exit 256", "exit -1", "\x00",
]  # fmt: skip
CHANGES = {"write_file", "edit_file", "delete", "execute"}
QUIET = "only look: "  # starts the task of a subagent that runs next to other calls, so it must not change files
ERRORS = [(500, {"error": {"message": "broken"}}), (400, {"error": {"message": "bad é"}}), check_run.OVERFLOW]


def some_text(dice: random.Random, most: int = 12) -> str:
    end = dice.choice(["\n", "\n", "\n", "\r\n", "\r", " ", ""])
    return end.join("".join(dice.choices(WORDS, k=dice.randint(1, 3))) for _ in range(dice.randint(0, most))) + dice.choice(["", "\n"])


def file_name(dice: random.Random) -> str:
    folder = dice.choice(FOLDERS)
    return (folder + "/" if folder else "") + dice.choice(STEMS) + dice.choice(ENDINGS)


def make_files(dice: random.Random, root: Path) -> list[str]:
    names = []
    for _ in range(dice.randint(0, 12)):
        name = file_name(dice)
        kind = dice.random()
        if kind < 0.3:
            body = dice.choice(BYTES)
        elif kind < 0.4:
            body = "".join(f"{i} {dice.choice(WORDS)}\n" for i in range(dice.choice([999, 1000, 1001, 2500]))).encode()
        elif kind < 0.45:
            body = ("w" * dice.choice([1999, 2000, 2001, 5000, 5001, 90000]) + "\n" + "tail").encode()
        else:
            body = some_text(dice).encode()
        try:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(body)
        except OSError:
            continue
        names.append("/" + name)
    (root / "dir").mkdir()
    for _ in range(dice.randint(0, 4)):
        folder = root / dice.choice(["skills", "more", "dir"]) / dice.choice(["tea", "a-b", "A b", "é", "brew", "plain"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_bytes(skill_file(dice).encode())
    if dice.random() < 0.3:
        (root / "notes.md").write_text(some_text(dice) + dice.choice(["<!-- a -->", "<!-- open", "```\n<!-- b -->\n```", "-->", "<!--\n-->x<!---->", "`<!-- c -->`"]) + some_text(dice))
    (root / "loop").symlink_to("loop")
    (root / "inside").symlink_to("src")
    (root / "to-a").symlink_to("a.txt")
    (root / "locked.txt").write_text("locked")
    (root / "locked.txt").chmod(0)
    (root / "locked").mkdir()
    (root / "locked").chmod(0)
    return names


def skill_file(dice: random.Random) -> str:
    """A skill, or something close to one."""
    value = lambda: dice.choice(["tea", "Make tea", "a-b", "A b", "", "'quoted'", '"two\\nlines"', "|\n  block\n  text", ">-\n  folded\n  text", "[a, b]", "{a: 1}", "3", "1.50", "true", "null", "~", "2024-01-02", "a: b", "a # b", "é 😀", "*x", "&x y", "!!str 5", "- a", "x" * 1100, "<b>"])  # noqa: E731
    keys = ["name", "description", *dice.sample(["license", "allowed-tools", "compatibility", "metadata", "other", "name"], 2)]
    lines = [f"{key}: {value() if dice.random() < 0.7 else 'plain'}" for key in keys if dice.random() < 0.95]
    start, end = dice.choice(["---\n"] * 6 + ["--- \n", "\n---\n", "---\r\n", "\ufeff---\n"]), dice.choice(["\n---\n"] * 6 + ["\n--- \n", "\n", "\n---", "\n...\n"])
    return start + "\n".join(lines) + end + some_text(dice, 3)


def odd_value(dice: random.Random) -> object:
    return dice.choice([None, True, False, 0, 1, -1, 1.0, 1.5, 1e30, 2**63 - 1, "", "1", " 2 ", "1.0", "true", "no", [], {}, ["a"], {"a": 1}, "x"])


def messages_of(request: dict) -> list[dict]:
    """What the model is told. The Responses API has items instead, which may have no role, and text in blocks."""
    if "messages" in request:
        return request["messages"]
    texts = [(item, item.get("content")) for item in request["input"]]
    return [{"role": item.get("type"), **item, "content": "".join(b.get("text", "") for b in text) if isinstance(text, list) else text} for item, text in texts]


class Talk:
    """The model of one conversation, a function of the seed and of what it is sent."""

    def __init__(self, seed: int) -> None:
        self.seed, self.names, self.lock, self.asked = seed, ["/a.txt"], threading.Lock(), collections.Counter()
        dice = random.Random(seed)
        self.env = {name: "1" for name in ("TODOS", "EXECUTE", "STREAM") if dice.random() < 0.4}
        if dice.random() < 0.15:
            self.env |= {"CONTEXT_WINDOW": dice.choice(["3000", "6000", "9000", "20000", "60000"])}
        if dice.random() < 0.15:
            self.env["MEMORY"] = dice.choice(["/notes.md", "/a.txt:/gone.md", "/raw.bin", "/dir", "/notes.md:/notes.md", "notes.md", "/", "/big.txt", "/locked.txt", "/loop", "/../x", "~/x", "/to-a", "/dir/a:/a.txt"])
        if dice.random() < 0.15:
            self.env["SKILLS"] = dice.choice(["/skills/", "/skills:/more", "/dir", "/skills:/skills", "skills", "/", "/gone", "/a.txt", "/locked:/skills", "/loop", "/more:/dir:/skills", "/../x", "/inside"])
        if dice.random() < 0.15:
            self.env["MODEL"] = dice.choice([name for name in check_run.PROFILED if not name.startswith("anthropic:")])
        self.turns = dice.choice([1, 1, 2, 3])
        if self.turns > 1:
            self.env["THREAD"] = "1"
            if dice.random() < 0.5:
                tools = dice.sample(["ls", "delete", "write_file", "edit_file", "execute", "task", "read_file"], 2)
                self.env["INTERRUPT_ON"] = json.dumps({tool: dice.choice([True, True, {"allowed_decisions": ["approve", "reject"]}]) for tool in tools})
        self.prompts = [(some_text(dice, 3) * (3000 if self.turns > 1 and dice.random() < 0.05 else 1)).replace("\x00", "") or "go" for _ in range(self.turns)]
        self.restarts = self.turns > 1 and dice.random() < 0.4
        self.fails = dice.random() < 0.1
        self.garbles = dice.random() < 0.15

    def path(self, dice: random.Random) -> str:
        kind = dice.random()
        if kind < 0.55:
            return dice.choice(self.names)
        if kind < 0.75:
            return "/" + file_name(dice)
        return dice.choice(ODD_PATHS)

    def arguments(self, dice: random.Random, name: str) -> object:
        path = self.path(dice)
        if re.search("codex|gpt-6", self.env.get("MODEL", "")):
            path = path.replace(".pptx", ".bin")  # These models take one as a file, which Blood does not send yet.
        text = lambda: dice.choice(WORDS) if dice.random() < 0.5 else some_text(dice, 5)  # noqa: E731
        maybe = lambda key, value: {key: value} if dice.random() < 0.5 else {}  # noqa: E731
        folder = dice.choice(["/", "/src", None, path, dice.choice(ODD_PATHS)])
        made = {
            "ls": lambda: {"path": folder or "/"},
            "read_file": lambda: {"file_path": path} | maybe("offset", dice.choice([0, 1, 2, 5, 999, 1000, 10**6, -1])) | maybe("limit", dice.choice([1, 2, 10, 1000, 5000, 0, -1])),
            "write_file": lambda: {"file_path": path, "content": some_text(dice, 20)},
            "edit_file": lambda: {"file_path": path, "old_string": text(), "new_string": text()} | maybe("replace_all", dice.random() < 0.7),
            # Not the root: it holds a folder that cannot be listed, and what `rmtree` deletes before it fails depends on the disk.
            "delete": lambda: {"file_path": path if path.strip("/.") else "/dir"},
            "glob": lambda: {"pattern": dice.choice(GLOBS)} | maybe("path", folder),
            "grep": lambda: {"pattern": text()} | maybe("path", folder) | maybe("glob", dice.choice(GLOBS)) | maybe("output_mode", dice.choice(["files_with_matches", "content", "count", "other"])) | ({"path": "/a.txt", "max_count": dice.choice([1, 2, 0, -1])} if dice.random() < 0.3 else {}),
            "execute": lambda: {"command": dice.choice(SHELL)} | maybe("timeout", dice.choice([None, 5, 0, -1, 3601])),
            "task": lambda: {"description": f"{dice.random()} {text()}", "subagent_type": "general-purpose" if dice.random() < 0.9 else text()},
            "write_todos": lambda: {"todos": [{"content": text(), "status": dice.choice(["pending", "in_progress", "completed", "completed", "odd"])} for _ in range(dice.randint(0, 3))]},
        }.get(name, dict)()
        if dice.random() < 0.08:
            kind = dice.randrange(4)
            if kind == 0 and made:
                made[dice.choice(list(made))] = odd_value(dice)
            elif kind == 1 and made:
                made.pop(dice.choice(list(made)))
            elif kind == 2:
                made[dice.choice(["extra", "path", "limit", "file_path"])] = odd_value(dice)
            else:
                whole = json.dumps(made, ensure_ascii=False)  # Cut between two `\u` escapes, it would hold half a character.
                return dice.choice([whole[: dice.randint(0, len(whole))], whole + "}", "[" + whole + "]", json.dumps(whole), " " + whole + "\n", "```json\n" + whole + "\n```", whole.replace('"', "'")])
        if name == "delete" and made.get("file_path") == "":
            made["file_path"] = " "
        return json.dumps(made, ensure_ascii=dice.random() < 0.5)

    def reply(self, request: dict) -> object:
        messages = messages_of(request)
        said = [m["content"] for m in messages if m["role"] == "user"]
        key = json.dumps([self.seed, said, len(messages)])
        with self.lock:
            self.asked[key] += 1
            nth = self.asked[key]
        dice = random.Random(hashlib.sha256(f"{key} {nth}".encode()).digest())
        since = next((i for i, m in enumerate(reversed(messages)) if m["role"] == "user"), 0)
        if not request.get("tools") or nth > 6:
            return {"content": "a summary"}
        if self.fails and dice.random() < 0.2:
            return dice.choice(ERRORS)
        if dice.random() < 0.12 + since / 60:
            return {"content": some_text(dice, 3)}
        names = [tool.get("function", tool)["name"] for tool in request["tools"]]
        many = dice.choice([1, 1, 1, 2, 3, 5])
        if many > 1 or said[0].startswith(QUIET):
            names = [name for name in names if name not in CHANGES]
        found = []
        for i in range(many):
            name = dice.choice(names) if dice.random() < 0.97 else dice.choice(["fly", "", "LS"])
            arguments = self.arguments(dice, name)
            found.append(call(name, arguments.replace('"description": "', f'"description": "{QUIET}') if many > 1 else arguments, f"c{len(messages)}_{i}"))
        if many > 1 and dice.random() < 0.3 and not said[0].startswith(QUIET):
            found = [call("write_file", json.dumps({"file_path": f"/made{len(messages)}/{i}/{file_name(dice)}", "content": some_text(dice)}), f"w{len(messages)}_{i}") for i in range(many)]
        if dice.random() < 0.03 and "THREAD" not in self.env:
            found[-1]["id"] = dice.choice([None, "", found[0]["id"]])
        return {"content": dice.choice([None, None, "", "Looking.", "é\n"]), "tool_calls": found, **({"reasoning_content": "hm", "refusal": None} if dice.random() < 0.1 else {})}

    def decisions(self, turn: int, question: dict) -> dict:
        dice = random.Random(f"{self.seed} {turn} {json.dumps(question, sort_keys=True)}")
        made = []
        for asked in question["action_requests"]:
            edit = {"name": asked["name"], "args": json.loads(json.dumps(asked["args"]))}
            made.append(dice.choice([YES, YES, {"type": "reject"}, {"type": "reject", "message": some_text(dice, 2)}, {"type": "respond", "message": "by hand"}, {"type": "edit", "edited_action": edit}]))
        return {"decisions": made}


def next_steps(talk: Talk, answer: "callable") -> list:
    """Say each prompt and answer the questions, until the conversation is over or fails."""
    said = []
    for turn, prompt in enumerate(talk.prompts):
        step = {"say": prompt}
        for _ in range(8):
            reply = answer(step)
            # Upstream lists the questions of parallel subagents as they come, Blood in the order of the calls.
            said.append(reply and {"answer": reply["answer"], "questions": sorted(map(json.dumps, reply["questions"]))})
            if reply is None:
                return said
            if not reply["questions"]:
                break
            dice = random.Random(f"{talk.seed} {turn} {len(said)} odd step")
            if dice.random() < 0.1:
                step = dice.choice([{"say": "never mind"}, {"continue": True}, {"resume": {"decisions": [YES]}}, {"resume": {"decisions": [YES, YES]}}, {"resume": {"decisions": []}}, {"resume": {"decisions": {"a": 1}}}, {"resume": "yes"}, {"resume": {"decisions": [{"type": "approve", "extra": 1}]}}, {"resume": {"decisions": [{"type": "odd"}]}}, {"resume": {"decisions": [{}]}}, {"resume": {"decisions": [{"type": "edit"}]}}, {"resume": {"decisions": [{"type": "respond"}]}}])
                continue
            step = {"resume": {i: talk.decisions(turn, value) for i, value in zip(reply["ids"], reply["questions"], strict=True)}}
        else:
            return said
    return said


def python(talk: Talk, root: Path, url: str) -> list:
    env = talk.env
    name = env.get("MODEL", "gpt-4.1-mini")
    model = ChatOpenAI(model=name, base_url=url, api_key="fake", streaming="STREAM" in env)
    if window := env.get("CONTEXT_WINDOW"):
        model.profile = {**(model.profile or {}), "max_input_tokens": int(window)}
    options = {key.lower(): env[key].split(":") for key in ("MEMORY", "SKILLS") if key in env}
    if "INTERRUPT_ON" in env:
        options["interrupt_on"] = json.loads(env["INTERRUPT_ON"])
    backend = LocalShellBackend(root_dir=root, virtual_mode=True, inherit_env=True) if "EXECUTE" in env else FilesystemBackend(root_dir=root, virtual_mode=True)
    agent = create_deep_agent(model=model, backend=backend, middleware=[TodoListMiddleware()] if "TODOS" in env else [], checkpointer=InMemorySaver() if "THREAD" in env else None, **options)

    def answer(step: dict) -> dict | None:
        given = {"messages": [{"role": "user", "content": step["say"]}]} if "say" in step else Command(resume=step["resume"]) if "resume" in step else None
        try:
            state = agent.invoke(given, {"configurable": {"thread_id": "t"}})
        except Exception as error:  # noqa: BLE001
            talk.error = f"{type(error).__name__}: {error}"
            return None
        asked = state.get("__interrupt__") or []
        return {"answer": None if asked else state["messages"][-1].text, "questions": [q.value for q in asked], "ids": [q.id for q in asked]}

    return next_steps(talk, answer)


def blood(talk: Talk, root: Path, url: str) -> list:
    env = {**os.environ, "ROOT": str(root), "URL": f"{url}/chat/completions", **talk.env}
    if "THREAD" not in env:
        done = subprocess.run([REPO / "deepagents", "run"], env={**env, "PROMPT": talk.prompts[0]}, capture_output=True, timeout=60)
        talk.error = done.stderr.decode()
        if done.returncode == 1 and talk.error.startswith("deepagents: "):
            return [None]
        assert done.returncode == 0, done
        return [{"answer": done.stdout.decode().removeprefix("RESULT ").removesuffix("\n"), "questions": []}]
    with tempfile.TemporaryDirectory() as kept:
        if talk.restarts:
            env["CHECKPOINTS"] = f"{kept}/t.db"
        running: list[subprocess.Popen] = []

        def end() -> None:
            program = running.pop()
            _, errors = program.communicate(timeout=60)
            talk.error = errors.decode()
            assert program.returncode == 0 or (program.returncode == 1 and talk.error.startswith("deepagents: ")), (program.returncode, talk.error[-1500:])

        def answer(step: dict) -> dict | None:
            if not running:
                running.append(subprocess.Popen([REPO / "deepagents", "run"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            running[0].stdin.write(json.dumps(step).encode() + b"\n")
            running[0].stdin.flush()
            line = running[0].stdout.readline()
            if not line or talk.restarts:
                end()
            if not line:
                return None
            reply = json.loads(line)
            asked = reply.get("interrupts", [])
            return {"answer": reply["answer"], "questions": [q["value"] for q in asked], "ids": [q["id"] for q in asked]}

        try:
            return next_steps(talk, answer)
        finally:
            if running:
                end()


def conversation(request: dict) -> str:
    return json.dumps([m["content"] for m in messages_of(request) if m["role"] == "user"][:1])


def divergence(want: list[dict], got: list[dict]) -> str:
    """Subagents that run at once interleave, so each conversation is compared by itself, in order."""
    left, right = ({key: [r for r in side if conversation(r) == key] for key in map(conversation, side)} for side in (want, got))
    for key in left:
        if key in right and (where := report.divergence(left[key], right[key])):
            return f"{where}\n    {asked_for(left[key], right[key])}"
    lone = [*(f"only Python asks about {key[:80]}" for key in left if key not in right), *(f"only Blood asks about {key[:80]}" for key in right if key not in left)]
    return "\n    ".join(lone)


def observe(side: "callable", seed: int) -> dict:
    logging.disable()  # upstream logs what it could not read
    talk = Talk(seed)

    def prepared(root: Path, url: str, _: dict) -> list:
        talk.names += make_files(random.Random(f"files {seed}"), root)
        talk.root = str(root).encode()
        (root.parent / "linked root é").symlink_to(root)
        spelled = random.Random(f"root {seed}").choice([root, root, f"{root}/", f"{root}/../root", f"{root}//.", root.parent / "linked root é"])
        try:
            return side(talk, spelled, url)
        finally:
            for name in ("locked.txt", "locked"):
                if (root / name).exists():
                    (root / name).chmod(0o700)

    check_run.serve = lambda *_: answering(talk)
    seen = check_run.observe(prepared, {}, [])
    seen["files"] = {name: body.replace(talk.root, b"<root>") for name, body in seen["files"].items()}
    error = getattr(talk, "error", "").replace(str(Path(os.fsdecode(talk.root)).parent), "<tmp>")
    return seen | {"error": error.removeprefix("deepagents: ").strip()}


def garbled(talk: Talk, request: dict, body: object) -> object:
    """The reply with one value replaced or missing, now and then."""
    dice = random.Random(f"{talk.seed} {len(messages_of(request))} garbled")
    if not talk.garbles or dice.random() < 0.7:
        return body
    body = json.loads(json.dumps(body))
    places = []

    def visit(value: object) -> None:
        for key in value if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else ():
            # Python fails on a reason that is a list, and later on counts that are text. Blood reads neither. A reply of
            # another role ends the turn in Python, which `docs/COMPONENTS.md` lists as a gap.
            if key not in ("finish_reason", "role") and not str(key).endswith("_tokens"):
                places.append((value, key))
            visit(value[key])

    visit(body)
    where, key = dice.choice(places)
    if dice.random() < 0.3:
        del where[key]
    else:
        where[key] = odd_value(dice)
    return body


def pieces(reply: dict) -> list[dict]:
    """The reply as a server streams it, cut anywhere."""
    dice = random.Random(json.dumps(reply))

    def cut(text: str) -> list[str]:
        at = sorted(dice.randint(0, len(text)) for _ in range(dice.randint(0, 4)))
        return [text[a:b] for a, b in zip([0, *at], [*at, len(text)])]

    out = [{**reply, "role": "assistant", "content": reply["content"] and "", "tool_calls": None}] if dice.random() < 0.7 else []
    out += [{"content": part} for part in cut(reply["content"] or "")]
    for i, asked in enumerate(reply.get("tool_calls", [])):
        first, *rest = cut(asked["function"]["arguments"])
        out.append({"tool_calls": [{"index": i, **asked, "function": {"name": asked["function"]["name"], "arguments": first}}]})
        out += [{"tool_calls": [{"index": i, "function": {"arguments": part}}]} for part in rest]
    return out


def answering(talk: Talk) -> object:
    """`check_run`'s scripted model, with each reply made when it is asked for."""

    class Replies(list):
        def __bool__(self) -> bool:
            return True

    model = serve([])
    fixed = model.respond

    def respond(request: dict) -> tuple[int, dict]:
        reply = talk.reply(request)
        if isinstance(reply, tuple):
            return reply
        if "input" in request:
            body = json.dumps(check_run.responses_reply(reply, request.get("stream", False)))
            # Every item a server makes has an id of its own.
            own = hashlib.sha256(f"{conversation(request)} {len(messages_of(request))} {body}".encode()).hexdigest()[:12]
            return 200, json.loads(re.sub(r"\b(msg|fc|resp)_", rf"\1_{own}_", body))
        if request.get("stream"):
            return 200, {"deltas": garbled(talk, request, pieces(reply)), "choices": None}
        status, body = fixed(request)
        body["choices"][0]["message"] = {"role": "assistant", **reply}
        return status, garbled(talk, request, body)

    model.respond = respond
    return model


def compare(seed: int) -> tuple[int, str]:
    """Where the sides differ.

    Upstream does not always do the same twice: ripgrep's threads decide which matches
    come first, and of two calls that fail at once either may end the run."""
    if not (where := compared(seed)[1]):
        return seed, ""
    for _ in range(3):
        if not compared(seed)[1]:
            return seed, ""
    first, *others = (json.dumps([(run := observe(python, seed))["requests"], run["answer"], run["error"]]) for _ in range(5))
    return seed, "" if any(other != first for other in others) and "CRASH" not in where else where


def compared(seed: int) -> tuple[int, str]:
    try:
        want, got = observe(python, seed), observe(blood, seed)
    except Exception:  # noqa: BLE001
        return seed, "CRASH " + traceback.format_exc()[-1500:]
    if where := divergence(want["requests"], got["requests"]):
        return seed, f"{where}\n    Python: {want['error'][:300]!r}\n    Blood: {got['error'][:300]!r}"
    for key in ("answer", "files", "error"):
        if want[key] != got[key]:
            a, b = want[key], got[key]
            if key == "files":
                a, b = ({k: v[:200] for k, v in x.items() if y.get(k) != v} for x, y in ((a, b), (b, a)))
            return seed, f"{key}: Python {str(a)[-700:]}\n    Blood {str(b)[-700:]}\n    Python: {want['error'][:300]!r}\n    Blood: {got['error'][:300]!r}"
    return seed, ""


def asked_for(left: list[dict], right: list[dict]) -> str:
    """The tool call whose result first differs."""
    for a, b in zip(left, right):
        for m, n in zip(messages_of(a), messages_of(b)):
            if m != n:
                calls = [c["function"] for r in messages_of(a) for c in r.get("tool_calls") or [] if c["id"] == m.get("tool_call_id")]
                calls += [item for item in a.get("input", []) if item.get("type") == "function_call" and item["call_id"] == m.get("call_id")]
                return json.dumps(calls)[:700]
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=200)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--only", type=int)
    parser.add_argument("--show", type=int, default=10)
    args = parser.parse_args()
    seeds = [args.only] if args.only is not None else range(args.seed, args.seed + args.runs)
    with multiprocessing.get_context("spawn").Pool(min(len(seeds), os.cpu_count() or 1)) as pool:
        bad = [(seed, where) for seed, where in pool.imap_unordered(compare, seeds) if where]
    for seed, where in sorted(bad)[: args.show]:
        print(f"seed {seed}: {where}")
    print(f"run: {len(seeds) - len(bad)} of {len(seeds)} random conversations are the same")
    return int(bool(bad))


if __name__ == "__main__":
    sys.exit(main())
