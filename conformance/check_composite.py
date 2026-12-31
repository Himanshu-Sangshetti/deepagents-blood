"""Make the same random calls to upstream's composite backend and to Blood's, and compare every answer and every call the
backends behind it received.

    .venv/bin/python conformance/check_composite.py [ROUNDS]

The backends are scripted: each answers from its own random stream, with errors, cut results, the shapes of older
signatures and transfers that come back short.
"""

import asyncio
import json
import random
import subprocess
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIDES = {"upstream": ROOT / ".upstream/repo/libs/deepagents", "blood": ROOT / "conformance/shim"}
PREFIXES = ["/", "/a", "/a/", "/a/b/", "/ab/", "/é/", "/memories/", "/日本/x/", "a/", "//", "/a//", ""]
PATHS = ["/", "", "/a", "/a/", "/a/b", "/a/b/c.txt", "/ab", "/abc", "/é/f", "/memories", "/memories/", "/memories/n.md",
         "/日本/x/y", "a/z", "//", "/a//d", "/other/f.py", "relative"]
PATTERNS = ["*", "**/*.py", "/*.py", "/a/*", "a/**", "/a/b/*.md", "//a/*", "memories/*", "/memories/**", "é/*", ""]


def one(args, side, rounds):
    sys.path.insert(0, str(side))
    from deepagents.backends.composite import CompositeBackend
    from deepagents.backends.protocol import (
        BackendProtocol, DeleteResult, EditResult, ExecuteResponse, FileDownloadResponse, FileUploadResponse,
        GlobResult, GrepResult, LsResult, ReadResult, SandboxBackendProtocol, WriteResult,
    )

    class Scripted(BackendProtocol):
        def __init__(self, name, rng, log):
            self.name, self.rng, self.log = name, rng, log

        def said(self, *call):
            self.log.append([self.name, *call])

        def error(self):
            return self.rng.choice([None] * 8 + ["", f"Error: {self.name} broke"])

        def infos(self):
            out = []
            for _ in range(self.rng.randint(0, 3)):
                info = {"path": self.rng.choice(PATHS)}
                if self.rng.random() < 0.6:
                    info["is_dir"] = self.rng.random() < 0.5
                if self.rng.random() < 0.3:
                    info["extra"] = [1, None, "é"]
                out.append(info)
            return out

        def matches(self):
            return [{"path": self.rng.choice(PATHS), "line": self.rng.randint(1, 9), "text": "t"} for _ in range(self.rng.randint(0, 4))]

        def ls(self, path):
            self.said("ls", path)
            if self.rng.random() < 0.15:
                return self.infos()
            return LsResult(error=self.error(), entries=self.rng.choice([None, self.infos(), self.infos()]))

        def read(self, file_path, offset=0, limit=2000):
            self.said("read", file_path, offset, limit)
            return ReadResult(error=f"{self.name}:{file_path}")

        def grep(self, pattern, path=None, glob=None, *, max_count=None, ignore_case=False):
            self.said("grep", pattern, path, glob, max_count, ignore_case)
            shape = self.rng.random()
            if shape < 0.08:
                return self.matches()
            if shape < 0.12:
                return "Error: old style"
            return GrepResult(error=self.error(), matches=self.rng.choice([None, self.matches(), self.matches()]),
                              truncated=self.rng.random() < 0.2)

        async def agrep(self, pattern, path=None, glob=None, *, max_count=None, ignore_case=False):
            return self.grep(pattern, path, glob, max_count=max_count, ignore_case=ignore_case)

        def glob(self, pattern, path=None):
            self.said("glob", pattern, path)
            if self.rng.random() < 0.15:
                return self.infos()
            cut = self.rng.random() < 0.3
            return GlobResult(error=self.error(), matches=self.rng.choice([None, self.infos(), self.infos()]), truncated=cut,
                              truncation_reason=self.rng.choice([None, "budget", "unreadable", "transport"]) if cut else None)

        def reported(self, path):
            return self.rng.choice([None, path, "/elsewhere"])

        def write(self, file_path, content):
            self.said("write", file_path, content)
            return WriteResult(error=self.error(), path=self.reported(file_path))

        def edit(self, file_path, old_string, new_string, replace_all=False):
            self.said("edit", file_path, old_string, new_string, replace_all)
            return EditResult(error=self.error(), path=self.reported(file_path), occurrences=self.rng.choice([None, 2]))

        def delete(self, file_path):
            self.said("delete", file_path)
            if self.rng.random() < 0.3:
                raise NotImplementedError
            return DeleteResult(error=self.error(), path=self.reported(file_path))

        def upload_files(self, files):
            self.said("upload", [[p, c.decode("latin-1")] for p, c in files])
            done = [FileUploadResponse(path=p, error=self.rng.choice([None, "permission_denied"])) for p, _ in files]
            return done[: len(done) - (self.rng.random() < 0.2)]

        def download_files(self, paths):
            self.said("download", list(paths))
            done = [FileDownloadResponse(path=p, content=self.rng.choice([None, b"", b"\xff\x00" + p.encode()]),
                                         error=self.rng.choice([None, "file_not_found"])) for p in paths]
            return done[: len(done) - (self.rng.random() < 0.2)]

    class Old(Scripted):
        def grep(self, pattern, path=None, glob=None):
            return super().grep(pattern, path, glob)

        async def agrep(self, pattern, path=None, glob=None):
            return super().grep(pattern, path, glob)

    class Plain(Scripted):
        """Leaves `agrep` to the base class, which caps the result itself."""

        agrep = BackendProtocol.agrep

        def grep(self, pattern, path=None, glob=None, *, max_count=None, ignore_case=False):
            self.said("grep", pattern, path, glob, max_count, ignore_case)
            return GrepResult(error=self.error(), matches=self.rng.choice([None, self.matches(), self.matches()]))

    class Shell(Scripted, SandboxBackendProtocol):
        def execute(self, command, *, timeout=None):
            self.said("execute", command, timeout)
            return ExecuteResponse(output=command, exit_code=0)

    class OldShell(Scripted, SandboxBackendProtocol):
        def execute(self, command):
            self.said("execute", command)
            return ExecuteResponse(output=command, exit_code=1)

    def shown(value):
        if is_dataclass(value):
            return [type(value).__name__, shown(asdict(value))]
        if isinstance(value, dict):
            return [[k, shown(v)] for k, v in value.items()]
        if isinstance(value, (list, tuple)):
            return [shown(v) for v in value]
        if isinstance(value, bytes):
            return ["bytes", value.decode("latin-1")]
        return value

    def request(rng):
        path = lambda: rng.choice(PATHS)
        name = rng.choice(["ls", "read", "grep", "grep", "glob", "glob", "write", "edit", "delete", "execute", "upload_files",
                           "download_files"])
        arguments = {
            "ls": lambda: ((path(),), {}),
            "read": lambda: ((path(), rng.choice([0, 5]), rng.choice([1, 2000])), {}),
            "grep": lambda: (("needle", rng.choice([None, path()]), rng.choice([None, "*.py"])),
                             {"max_count": rng.choice([None, None, -3, -1, 0, 1, 2, 3, 7]), "ignore_case": rng.random() < 0.3}),
            "glob": lambda: ((rng.choice(PATTERNS), rng.choice([None, "/", path()])), {}),
            "write": lambda: ((path(), "body"), {}),
            "edit": lambda: ((path(), "a", "b", rng.random() < 0.5), {}),
            "delete": lambda: ((path(),), {}),
            "execute": lambda: (("ls",), {"timeout": rng.choice([None, 5])}),
            "upload_files": lambda: (([(path(), bytes([i, 255])) for i in range(rng.randint(0, 5))],), {}),
            "download_files": lambda: (([path() for _ in range(rng.randint(0, 5))],), {}),
        }[name]()
        return name, *arguments

    for seed in range(args, args + rounds):
        rng, log = random.Random(seed), []
        kinds = [Scripted, Scripted, Scripted, Old, Plain]
        default = rng.choice([*kinds, Shell, OldShell])("default", random.Random(rng.random()), log)
        routes = {}
        for i, prefix in enumerate(rng.sample(PREFIXES, rng.randint(0, 4))):
            shared = rng.random()
            if shared < 0.1:
                routes[prefix] = default
            elif shared < 0.2 and routes:
                routes[prefix] = rng.choice(list(routes.values()))
            else:
                routes[prefix] = rng.choice(kinds)(f"route{i}", random.Random(rng.random()), log)
        composite = CompositeBackend(default, routes)
        answers = [["routes", list(routes), [p for p, _ in composite.sorted_routes]]]
        for _ in range(12):
            name, positional, keywords = request(rng)
            is_async = rng.random() < 0.4
            method = getattr(composite, f"a{name}" if is_async else name)
            try:
                result = asyncio.run(method(*positional, **keywords)) if is_async else method(*positional, **keywords)
                answer = shown(result)
            except Exception as error:  # noqa: BLE001
                answer = ["raised", type(error).__name__, str(error)]
            answers.append([name, is_async, shown(positional), keywords, answer, log.copy()])
            log.clear()
        print(json.dumps(answers), flush=True)


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    sides = {
        name: subprocess.run([sys.executable, __file__, "--side", str(path), str(rounds)], capture_output=True, text=True, check=False)
        for name, path in SIDES.items()
    }
    for name, done in sides.items():
        if done.returncode:
            sys.exit(f"{name} failed:\n{done.stderr[-3000:]}")
    upstream, blood = (sides[name].stdout.splitlines() for name in SIDES)
    assert len(upstream) == len(blood) == rounds, (len(upstream), len(blood))
    for seed, (ours, theirs) in enumerate(zip(blood, upstream, strict=True)):
        if ours != theirs:
            for a, b in zip(json.loads(theirs), json.loads(ours), strict=True):
                if a != b:
                    sys.exit(f"seed {seed} differs\nupstream: {json.dumps(a)}\nblood:    {json.dumps(b)}")
    print(f"composite backend: {rounds} random sessions agree with upstream")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--side"]:
        one(0, Path(sys.argv[2]), int(sys.argv[3]))
    else:
        main()
