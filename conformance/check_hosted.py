"""The Context Hub and LangSmith sandbox backends against upstream's, over the same fake clients.

The script runs itself once with upstream's package and once with the Blood shim, and compares what they answer.
"""

import asyncio
import gc
import json
import subprocess
import sys
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

SHIM = Path(__file__).parent / "shim"
if "--upstream" not in sys.argv:
    sys.path.insert(0, str(SHIM))

from langsmith.sandbox import ResourceNotFoundError, SandboxClientError
from langsmith.schemas import FileEntry, SkillEntry
from langsmith.utils import LangSmithAPIError, LangSmithConflictError, LangSmithNotFoundError

from deepagents.backends.context_hub import ContextHubBackend
from deepagents.backends.langsmith import LangSmithSandbox

PATHS = ["a.py", "src/b.py", "src/deep/c.md", ".hidden/d", "x.{py,md}", "[x]", "src_other/e", "ü/ß.txt", "-", "]"]
TEXT = "Straße\r\nSTRASSE\rhit\u2028hit\x0cHit\n\nlast"
GLOBS = [None, "", "*", "*.py", "src/*", "**/*.py", "/*.py", "?.py", "[!a]*", "[a-c]*", "[z-a]*", "[]]", "[-a]*", "*[", "[[]x]", "*.{py,md}"]
ROOTS = [None, "/", "src", "/src/", "/src/b.py", "/nope"]


class Hub:
    """A hub kept in memory, which refuses a commit whose parent is not its head."""

    def __init__(self, files):
        self.files = dict(files)
        self.head = 1
        self.pushes = 0
        self.fail = []

    def pull_agent(self, identifier):
        if self.fail and self.fail[0] == "pull":
            self.fail.pop(0)
            raise LangSmithAPIError("pull failed")
        if self.files is None:
            raise LangSmithNotFoundError(identifier)
        entries = {path: FileEntry(type="file", content=text) for path, text in self.files.items()}
        entries["skills/s"] = SkillEntry(type="skill", repo_handle="s")
        return SimpleNamespace(commit_hash=f"{self.head:08x}", files=entries)

    def push_agent(self, identifier, *, files, parent_commit):
        self.pushes += 1
        if self.fail:
            kind = self.fail.pop(0)
            if kind == "conflict":
                self.files["other.md"] = "theirs"
                self.head += 1
                raise LangSmithConflictError("409")
            raise LangSmithAPIError(kind)
        assert parent_commit == f"{self.head:08x}", (parent_commit, self.head)
        for path, entry in files.items():
            if entry is None:
                self.files.pop(path, None)
            else:
                self.files[path] = entry.content
        self.head += 1
        return f"https://host/context/agent/{self.head:08x}"


def plain(value):
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, bytes):
        return value.hex()
    if hasattr(value, "__dataclass_fields__"):
        out = {name: plain(getattr(value, name)) for name in value.__dataclass_fields__}
        if isinstance(out.get("file_data"), dict):
            out["file_data"] = {k: v for k, v in out["file_data"].items() if not k.endswith("_at")}
        return out
    return value


URLS = [
    "http://[::1/context/agent/0123abcd",
    "http://::1]/context/agent/0123abcd",
    "http://[nope]/context/agent/0123abcd",
    "http://[::1]:8/context/agent/0123abcd",
    "//host/context/agent/0123abcd?q",
    "/hub/-/agent:0123abcd#f",
    "HTTPS:/context/agent/0123abcd",
    " https://ho\tst/context/agent/0123abcd",
]


def url_answers():
    """Whether each URL a commit might return gives the next parent, or makes the backend pull again."""
    out = []
    for url in URLS:
        parents, pulls = [], []

        class Odd(Hub):
            def pull_agent(self, identifier, pulls=pulls):
                pulls.append(1)
                return super().pull_agent(identifier)

            def push_agent(self, identifier, *, files, parent_commit, parents=parents, url=url):
                parents.append(parent_commit)
                return url

        files = ContextHubBackend("-/agent", client=Odd({}))
        files.write("/a", "1")
        files.write("/b", "2")
        out.append([url, parents, len(pulls)])
    return out


def hub_answers():
    out = []
    hub = Hub({path: TEXT if i % 2 else f"hit {path}\n" for i, path in enumerate(PATHS)})
    files = ContextHubBackend("-/agent", client=hub)
    out += [files.get_linked_entries(), files.has_prior_commits()]
    for root in ROOTS:
        out.append(plain(files.ls(root if root is not None else "/")))
        for glob in GLOBS:
            out.append(plain(files.grep("hit", path=root, glob=glob)))
            if glob:
                out.append(plain(files.glob(glob, root)))
    for pattern in ["hit", "STRASSE", "", "nothing"]:
        out += [plain(files.grep(pattern, ignore_case=True)), plain(files.grep(pattern, max_count=2))]
    for path in ["/a.py", "/src/b.py", "/nope", "src/b.py"]:
        out += [plain(files.read(path, offset, limit)) for offset, limit in [(0, 2000), (2, 2), (-1, 1), (0, 0), (99, 1)]]
    out += [
        plain(files.edit("/src/b.py", "hit", "miss")),
        plain(files.edit("/src/b.py", "", "x")),
        plain(files.edit("/src/b.py", "absent", "x")),
        plain(files.edit("/nope", "a", "b")),
        plain(files.delete("/src/")),
        plain(files.delete("/src")),
        plain(files.upload_files([("//n", b"1"), ("/bad", b"\xff"), ("/n", b"2")])),
        plain(files.download_files(["/n", "n", "/gone"])),
    ]
    for fail in [["conflict"], ["conflict"] * 4, ["500"]]:
        hub.fail = list(fail)
        out += [plain(files.write("/w.md", str(fail))), plain(files.ls("/")), hub.pushes]
    out.append(hub.files)
    broken = Hub({})
    broken.fail = ["pull"] * 5
    files = ContextHubBackend("-/agent", client=broken)
    out += [plain(r) for r in (files.ls("/"), files.read("/a"), files.grep("a"), files.glob("*"), files.write("/a", "b"))]
    return out


class Sandbox:
    name = "fake"

    def __init__(self):
        self.stored = {}

    def read(self, path):
        content = self.stored.get(path)
        if content is None:
            raise ResourceNotFoundError("nope", resource_type="file")
        if isinstance(content, str):
            raise SandboxClientError(content)
        return content

    def write(self, path, content):
        if path.startswith("/ro"):
            raise SandboxClientError("read only")
        self.stored[path] = content


def sandbox_answers():
    out = []
    sdk = Sandbox()
    box = LangSmithSandbox(sdk)
    long = "é" * 200_000
    contents = [
        b"", b"\n", b"\r\n\r", b"a\nb\n\n", "x\u2028y\rz".encode(), b"\xff\x00", b"x" * 600_000,
        f"{long}\n{long}\n{long}".encode(), ("y" * 511_700 + "\n" + "é" * 500).encode(), b"\0" * (500 * 1024 + 1),
        "Is A Directory", "boom",
    ]
    for i, content in enumerate(contents):
        for suffix in (".txt", ".png"):
            path = f"/f{i}{suffix}"
            sdk.stored[path] = content
            out += [plain(box.read(path, offset, limit)) for offset, limit in [(0, 2000), (1, 1), (-5, -1), (7, 3)]]
            out.append(plain(box.download_files([path, "relative", "/missing"])))
    out.append(plain(box.upload_files([("/ok", b"1"), ("no", b"2"), ("/ro/x", b"3")])))
    return out


def interrupted():
    """A client that raises what is not an `Exception`: each caller it fails gets it, and the next call works."""
    out = []
    for method in ("push_agent", "pull_agent"):
        for kind in (KeyboardInterrupt, SystemExit):
            hub = Hub({})
            real = getattr(hub, method)
            raised = []

            def once(*args, real=real, kind=kind, raised=raised, **kwargs):
                if not raised:
                    raised.append(kind)
                    raise kind("stop")
                return real(*args, **kwargs)

            setattr(hub, method, once)
            files = ContextHubBackend("-/agent", client=hub)
            got = []

            def call(files=files, got=got):
                try:
                    got.append(plain(files.write("/a", "1")))
                except BaseException as error:  # noqa: BLE001
                    got.append(type(error).__name__)

            caller = threading.Thread(target=call, daemon=True)
            caller.start()
            caller.join(20)
            assert not caller.is_alive(), f"a write is still blocked after {method} raised {kind.__name__}"
            assert got == [kind.__name__], got
            out += [method, got[0], plain(files.write("/b", "2")), hub.files]
    return out


def let_go():
    """A backend that lives on keeps nothing of the calls that failed, however many."""
    hub = Hub({})
    files = ContextHubBackend("-/agent", client=hub)
    seen = []

    def fail(*args, **kwargs):
        error = LangSmithAPIError("x" * 100_000)
        seen.append(weakref.ref(error))
        raise error

    hub.push_agent = fail
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda i: files.write(f"/{i}", "1"), range(100)))
    assert all(reply.error.startswith("Hub unavailable: ") for reply in replies)
    files.ls("/")
    # The lanes that carried the last errors may still be ending.
    for _ in range(100):
        gc.collect()
        alive = sum(ref() is not None for ref in seen)
        if alive <= 1:
            return
        time.sleep(0.05)
    raise AssertionError(f"{alive} of {len(seen)} failures are still held")


def late_edits():
    """Edits queued after a conflict was raised still fail with it, whatever other calls finish in between."""
    out = []
    for reads in (False, True):
        for _ in range(5):
            hub = Hub({"e": "mine"})
            reloading = threading.Event()
            pull, push = hub.pull_agent, hub.push_agent
            refused = []

            def pull_agent(identifier, pull=pull, refused=refused, reloading=reloading):
                if refused:
                    reloading.set()
                    time.sleep(0.5)
                return pull(identifier)

            def push_agent(identifier, *, files, parent_commit, hub=hub, push=push, refused=refused):
                if not refused:
                    refused.append(1)
                    hub.files["e"] = "theirs"
                    hub.head += 1
                    raise LangSmithConflictError("409")
                return push(identifier, files=files, parent_commit=parent_commit)

            hub.pull_agent, hub.push_agent = pull_agent, push_agent
            files = ContextHubBackend("-/agent", client=hub)
            with ThreadPoolExecutor(10) as pool:
                write = pool.submit(files.write, "/w", "1")
                assert reloading.wait(20)
                if reads:
                    files.read("/e")
                edits = [pool.submit(files.edit, "/e", "mine", "new") for _ in range(8)]
                out.append([plain(write.result(20)), [plain(edit.result(20)) for edit in edits], hub.files])
    return out


def unprintable():
    """An exception that cannot describe itself reaches the caller as upstream's does, and the next write works."""
    out = []

    def broken(self):
        raise ZeroDivisionError("no description")

    def interrupting(self):
        raise KeyboardInterrupt

    kinds = [(base, names, dict.fromkeys(names, broken))
             for base in (RuntimeError, LangSmithAPIError, LangSmithNotFoundError, KeyboardInterrupt)
             for names in (["__str__"], ["__repr__"], ["__str__", "__repr__"])]
    kinds += [(base, ["__str__ interrupts"], {"__str__": interrupting}) for base in (RuntimeError, LangSmithAPIError)]
    kinds += [(RuntimeError, ["status_code"], {"status_code": property(broken)})]
    for base, names, members in kinds:
        kind = type(f"Odd{base.__name__}", (base,), members)
        for method in ("push_agent", "pull_agent"):
            hub = Hub({})
            real = getattr(hub, method)
            raised = []

            def once(*args, real=real, kind=kind, raised=raised, **kwargs):
                if not raised:
                    raised.append(1)
                    raise kind("stop")
                return real(*args, **kwargs)

            setattr(hub, method, once)
            files = ContextHubBackend("-/agent", client=hub)
            got = []

            def call(files=files, got=got):
                try:
                    got.append(plain(files.write("/a", "1")))
                except BaseException as error:  # noqa: BLE001
                    got.append(type(error).__name__)

            caller = threading.Thread(target=call, daemon=True)
            caller.start()
            caller.join(20)
            assert not caller.is_alive(), f"a write is still blocked after {method} raised {kind.__name__} {names}"
            out.append([base.__name__, names, method, got, plain(files.write("/b", "2")), hub.files])
    return out


def surrogates():
    files = ContextHubBackend("-/agent", client=Hub({}))
    out = [plain(files.write("/s", "a\udcffb \ud83d\ude00")), plain(files.read("/s"))]
    out += [plain(files.edit("/s", "b", "\udcfe")), plain(files.read("/s"))]
    return out


def concurrent():
    """Many callers of one backend: every change is committed, in far fewer commits than callers."""
    hub = Hub({})
    files = ContextHubBackend("-/agent", client=hub)
    with ThreadPoolExecutor(64) as pool:
        replies = list(pool.map(lambda i: files.write(f"/{i}", str(i)), range(400)))
    assert [r.error for r in replies] == [None] * 400
    assert len(hub.files) == 400 and hub.pushes < 100, hub.pushes

    async def gathered():
        return await asyncio.gather(*(files.aedit(f"/{i}", str(i), "done") for i in range(100)))

    assert [r.occurrences for r in asyncio.run(gathered())] == [1] * 100
    assert hub.files["99"] == "done"


def main() -> None:
    answers = {"hub": hub_answers(), "sandbox": sandbox_answers(), "interrupted": interrupted(), "surrogates": surrogates(), "urls": url_answers(), "late edits": late_edits(), "unprintable": unprintable()}
    if "--upstream" in sys.argv:
        print(json.dumps(answers))
        return
    theirs = subprocess.run([sys.executable, __file__, "--upstream"], capture_output=True, check=True, text=True).stdout
    theirs = json.loads(theirs.splitlines()[-1])
    for name, ours in json.loads(json.dumps(answers)).items():
        assert len(ours) == len(theirs[name]), name
        for index, (mine, expected) in enumerate(zip(ours, theirs[name])):
            assert mine == expected, f"{name}[{index}]:\n blood    {str(mine)[:600]}\n upstream {str(expected)[:600]}"
    concurrent()
    let_go()
    print(f"check_hosted: {sum(map(len, answers.values()))} answers as upstream's")


if __name__ == "__main__":
    main()
