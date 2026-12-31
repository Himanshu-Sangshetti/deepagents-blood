"""The two real setups the end-to-end tasks compare, and one measured run of a task on either.

    .e2e/python    upstream deepagents, installed from the pinned commit into its own venv
    .e2e/blood     the built binary
    .e2e/bin       the machine's commands without Python: the PATH of both agents

Every run gets a new directory with its own files, HOME, checkpoints and model server.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SETUP = REPO / ".e2e"
PYTHON = SETUP / "python/bin/python"
BLOOD = SETUP / "blood/deepagents"
TIME = Path("/usr/bin/time")
PYTHON_NAME = re.compile(r"^(py|pip|uv|conda)|python")
SESSION = re.compile(r"session_[0-9a-f]{32}")
SUMMARY_TIME = re.compile(r"(## Summarized at )[0-9T:.+-]+")

# What the standalone binary can be asked to do, and how a task that needs more is reported. When a capability
# lands, delete its line and teach `Blood` below to pass the setting.
MISSING = {
}


@dataclass
class Step:
    """What the agent said, what it waits for and what was on disk after one step."""

    answer: str | None
    pending: list[dict]
    files: dict[str, str]


@dataclass
class Outcome:
    steps: list[Step] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    requests: list[dict] = field(default_factory=list)
    mcp_calls: list[dict] = field(default_factory=list)
    leftovers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    times: list[list[float]] = field(default_factory=list)


def steady(text: str) -> str:
    """Upstream puts a random session in the name of a conversation history file, and the time in its text."""
    return SUMMARY_TIME.sub(r"\1TIME", SESSION.sub("session_ID", text))


def clean_env() -> dict[str, str]:
    """The runner's environment without any live-mode secrets, for setup and git subprocesses."""
    return {name: value for name, value in os.environ.items() if not name.startswith("E2E_LIVE_")}


@functools.lru_cache(maxsize=1)
def isolation_prefix() -> tuple[str, ...] | None:
    """Wrap an agent in its own user and PID namespace with its own /proc, so it cannot see the runner's /proc."""
    if sys.platform != "linux":
        return None
    candidates = ("/usr/bin/unshare", "/bin/unshare", shutil.which("unshare"))
    unshare = next((path for path in candidates if path and Path(path).exists()), None)
    if unshare is None:
        return None
    prefix = (unshare, "-Ur", "--pid", "--fork", "--mount-proc")
    try:
        probe = subprocess.run(
            [*prefix, "true"],
            env={"PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return prefix if probe.returncode == 0 else None


@functools.lru_cache(maxsize=1)
def init_program() -> str | None:
    """Build the small PID 1 helper that forwards signals and reports leftover descendants."""
    source = HERE / "init.c"
    target = SETUP / "init"
    try:
        if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
            return str(target)
        compiler = shutil.which("clang") or shutil.which("cc")
        if compiler is None:
            return None
        SETUP.mkdir(exist_ok=True)
        temporary = target.with_suffix(f".{os.getpid()}.tmp")
        done = subprocess.run(
            [compiler, "-O2", "-o", str(temporary), str(source)],
            capture_output=True,
            env=clean_env(),
        )
        if done.returncode != 0:
            temporary.unlink(missing_ok=True)
            return None
        os.replace(temporary, target)
        return str(target)
    except OSError:
        return None


def isolation_available() -> bool:
    return isolation_prefix() is not None and init_program() is not None


class Run:
    """The private directory of one run."""

    def __init__(self, base: Path, task) -> None:
        self.id = uuid.uuid4().hex
        self.base = base
        self.root = base / "root"
        self.mcp_log = base / "mcp.jsonl"
        for name in ("root", "home", "tmp"):
            (base / name).mkdir()
        for name, text in task.files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def env(self, path: Path) -> dict[str, str]:
        home, tmp = str(self.base / "home"), str(self.base / "tmp")
        return {"PATH": str(path), "HOME": home, "TMPDIR": tmp, "LANG": "C.UTF-8", "E2E_RUN": self.id}

    def snapshot(self) -> dict[str, str]:
        found = sorted(p for p in self.root.rglob("*") if p.is_file())
        texts = {str(p.relative_to(self.root)): p.read_text(errors="replace") for p in found}
        return {steady(name): steady(text) for name, text in texts.items()}

    def leftovers(self, *, reported: bool = True) -> list[tuple[int, str]]:
        """Processes of this run left behind, from /proc and from the isolated init's reports."""
        found = []
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                ours = f"E2E_RUN={self.id}".encode() in (entry / "environ").read_bytes()
                if ours or os.readlink(entry / "cwd").startswith(str(self.base)):
                    found.append((int(entry.name), (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode().strip()))
            except OSError:
                continue
        if reported:
            for path in sorted(self.base.glob("leftovers-*")):
                try:
                    lines = path.read_text(errors="replace").splitlines()
                except OSError:
                    continue
                found.extend((0, line.strip()) for line in lines if line.strip())
        return found


def link_commands(target: Path) -> Path:
    """Fill `target` with links to every command of the machine except Python's."""
    target.mkdir(parents=True)
    for folder in ("/bin", "/usr/bin"):
        for path in Path(folder).iterdir():
            link = target / path.name
            if not PYTHON_NAME.search(path.name) and not link.is_symlink():
                link.symlink_to(path)
    for name in ("python", "python3", "pip", "uv"):
        if shutil.which(name, path=str(target)):
            sys.exit(f"e2e: {name} is still on the agents' PATH")
    return target


def pin_name(requirement: str) -> str:
    return re.split(r"[=\\[; ]", requirement, maxsplit=1)[0]


def setup() -> None:
    """Build both sides from nothing."""
    pin = json.loads((REPO / "conformance/upstream.json").read_text())
    env = clean_env()
    subprocess.run([str(REPO / "conformance/setup.sh")], check=True, env=env)
    upstream = REPO / ".upstream/repo"
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=upstream, capture_output=True, text=True, check=True, env=env
    )
    changed = subprocess.run(
        ["git", "status", "--porcelain"], cwd=upstream, capture_output=True, text=True, check=True, env=env
    )
    if head.stdout.strip() != pin["commit"] or changed.stdout.strip():
        sys.exit("e2e: .upstream/repo is not a clean checkout of the pinned commit; delete .upstream")
    shutil.rmtree(SETUP, ignore_errors=True)
    SETUP.mkdir()
    init_program.cache_clear()
    if init_program() is None:
        sys.exit("e2e: cannot build the PID 1 helper conformance/scripted/init.c")
    setup_python()
    subprocess.run(["blood", "build"], cwd=REPO, check=True, env=env)
    install_blood(SETUP / "blood")


def python_stamp() -> str:
    """What the Python side is built from."""
    pinned = (REPO / "conformance/upstream.json", HERE / "requirements.txt")
    return hashlib.sha256(b"\0".join(path.read_bytes() for path in pinned)).hexdigest()


def ensure_python() -> None:
    """The Python side for a check that needs only that, built once. It needs conformance/setup.sh to have run."""
    stamp = SETUP / "python/stamp"
    if not stamp.exists() or stamp.read_text() != python_stamp():
        shutil.rmtree(SETUP / "python", ignore_errors=True)
        setup_python()


def setup_python() -> None:
    pin = json.loads((REPO / "conformance/upstream.json").read_text())
    env, upstream = clean_env(), REPO / ".upstream/repo"
    SETUP.mkdir(exist_ok=True)
    export = ["uv", "export", "-q", "--frozen", "--no-emit-project", "--no-emit-local", "--no-hashes"]
    pins = {}
    for package, name, extra in (("deepagents", "sdk", ["--no-default-groups"]), ("code", "code", [])):
        text = subprocess.run(
            [*export, *extra], cwd=upstream / "libs" / package, capture_output=True, text=True, check=True, env=env
        )
        pins[name] = [line for line in text.stdout.splitlines() if line and not line.lstrip().startswith("#")]
    # The SDK's lock file decides; the other one only pins what the SDK does not have.
    known = {pin_name(line) for line in pins["sdk"]}
    (SETUP / "sdk.txt").write_text("\n".join(pins["sdk"]) + "\n")
    (SETUP / "extras.txt").write_text("\n".join(line for line in pins["code"] if pin_name(line) not in known) + "\n")
    subprocess.run(["uv", "venv", "-q", "--python", pin["python"], str(SETUP / "python")], check=True, env=env)
    install = ["uv", "pip", "install", "-q", "--python", str(PYTHON)]
    wanted = ["-r", str(SETUP / "sdk.txt"), "-r", str(HERE / "requirements.txt"), "-c", str(SETUP / "extras.txt")]
    subprocess.run([*install, *wanted], check=True, env=env)
    # A copy, so that building the wheel leaves nothing behind in the checkout.
    source = SETUP / "source"
    shutil.rmtree(source, ignore_errors=True)
    shutil.copytree(upstream / "libs/deepagents", source, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    subprocess.run([*install, "--no-deps", str(source)], check=True, env=env)
    shutil.rmtree(source)
    subprocess.run([str(PYTHON), "-m", "compileall", "-q", str(SETUP / "python/lib")], check=False, env=env)
    shutil.rmtree(SETUP / "bin", ignore_errors=True)
    link_commands(SETUP / "bin")
    (SETUP / "python/stamp").write_text(python_stamp())


def python_version() -> str:
    """The version of the Python that runs upstream."""
    return subprocess.run(
        [str(PYTHON), "-V"], capture_output=True, text=True, check=True, env=clean_env()
    ).stdout.split()[1]


def install_blood(target: Path) -> Path:
    target.mkdir(parents=True)
    shutil.copy2(REPO / "deepagents", target / "deepagents")
    return target / "deepagents"


def children_cpu() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


class Process:
    """An agent process under GNU time, which reports peak memory even when the agent is killed."""

    def __init__(self, run: Run, command: list[str], env: dict[str, str], *, kind: str, isolate: bool = True) -> None:
        self.report = run.base / f"time-{uuid.uuid4().hex}"
        self.leftover_path = run.base / f"leftovers-{uuid.uuid4().hex}"
        self.kind = kind
        self.interrupted = False
        self.pending: list[dict] = []
        self.timed = TIME.exists() and sys.platform == "linux"
        isolation = isolation_prefix() if isolate else None
        init = init_program() if isolation else None
        if init is None:
            isolation = None
        self.isolated = isolation is not None
        prefix: list[str] = [str(TIME), "-q", "-o", str(self.report), "-f", "%M"] if self.timed else []
        if isolation:
            prefix.extend(isolation)
            prefix.extend([init, str(self.leftover_path), "--"])
        self.started_at = time.perf_counter()
        self.ready_at: float | None = None
        self.finished_at: float | None = None
        self.reported_leftovers: list[str] = []
        self.errors = (run.base / "stderr").open("a+")
        self.popen = subprocess.Popen(
            [*prefix, *command],
            env=env,
            cwd=run.base,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.errors,
            text=True,
            start_new_session=True,
        )

    def agent_pid(self) -> int:
        pid = self.popen.pid
        # GNU time forks its command, and unshare forks the agent into the new PID namespace.
        for _ in range(int(self.timed) + int(self.isolated)):
            children = Path(f"/proc/{pid}/task/{pid}/children")
            deadline = time.monotonic() + 2
            while True:
                try:
                    found = children.read_text().split()
                except OSError:
                    found = []
                if found:
                    pid = int(found[0])
                    break
                if time.monotonic() > deadline or self.popen.poll() is not None:
                    return pid
                time.sleep(0.005)
        return pid

    def interrupt(self, sig: signal.Signals) -> None:
        if self.popen.poll() is None:
            self.interrupted = True
            os.kill(self.agent_pid(), sig)

    def peak_kb(self) -> int:
        lines = self.report.read_text().split() if self.report.exists() else []
        return int(lines[-1]) if lines else 0


def ask_line(process: Process, step: dict) -> dict | None:
    """Send a step as a line of JSON and read the line that answers it."""
    try:
        process.popen.stdin.write(json.dumps(step) + "\n")
        process.popen.stdin.flush()
    except BrokenPipeError:
        return None
    line = process.popen.stdout.readline()
    return json.loads(line) if line else None


class Python:
    name = "python"

    def __init__(self, bin_dir: Path) -> None:
        self.bin = bin_dir

    def missing(self, task) -> list[str]:
        return []

    def start(self, run: Run, url: str, model: str, task, step: dict) -> Process:
        settings = {"model": model, "url": url, "root": str(run.root), **task.settings}
        for need, key in (("shell", "shell"), ("threads", "threads")):
            if need in task.needs:
                settings[key] = True
        if "checkpoints" in task.needs:
            settings["checkpoints"] = str(run.base / "checkpoints.sqlite")
        if "mcp" in task.needs:
            settings["mcp"] = mcp_servers(run)
        path = run.base / "settings.json"
        path.write_text(json.dumps(settings))
        process = Process(run, [str(PYTHON), str(HERE / "python_agent.py"), str(path)], run.env(self.bin), kind=self.name)
        if process.popen.stdout.readline().strip() == "READY":
            process.ready_at = time.perf_counter()
        return process

    def keeps(self, task) -> bool:
        return True

    def ask(self, process: Process, step: dict) -> dict | None:
        return ask_line(process, step)


def mcp_servers(run: Run) -> dict:
    return {"desk": {"command": sys.executable, "args": [str(HERE / "mcp_server.py"), str(run.mcp_log)]}}


class Blood:
    """`deepagents run`, set by environment variables: one prompt per process, or a conversation over stdin."""

    name = "blood"

    def __init__(self, bin_dir: Path, binary: Path = BLOOD) -> None:
        self.bin = bin_dir
        self.binary = binary

    def missing(self, task) -> list[str]:
        return [need for need in task.needs if need in MISSING]

    def keeps(self, task) -> bool:
        return "threads" in task.needs

    def start(self, run: Run, url: str, model: str, task, step: dict) -> Process | None:
        settings = {"THREAD": "1"} if self.keeps(task) else {"PROMPT": step["say"]}
        if "shell" in task.needs:
            settings["EXECUTE"] = "1"
        if "memory" in task.settings:
            settings["MEMORY"] = ":".join(task.settings["memory"])
        if "skills" in task.settings:
            settings["SKILLS"] = ":".join(task.settings["skills"])
        if "mcp" in task.needs:
            path = run.base / "mcp.json"
            path.write_text(json.dumps({"mcpServers": mcp_servers(run)}))
            settings["MCP_FILE"] = str(path)
        if "interrupt_on" in task.settings:
            settings["INTERRUPT_ON"] = json.dumps(task.settings["interrupt_on"])
        if "checkpoints" in task.needs:
            settings["CHECKPOINTS"] = str(run.base / "checkpoints.sqlite")
        if "context_window" in task.settings:
            settings["CONTEXT_WINDOW"] = str(task.settings["context_window"])
        env = {
            **run.env(self.bin),
            "ROOT": str(run.root),
            "URL": f"{url}/chat/completions",
            "MODEL": model,
            **settings,
        }
        process = Process(run, [str(self.binary), "run"], env, kind=self.name)
        process.thread = self.keeps(task)
        return process

    def ask(self, process: Process, step: dict) -> dict | None:
        if process.thread:
            if "decide" in step:
                kinds = [step["decide"].get(call["args"].get("file_path"), "reject") for call in process.pending]
                step = {"resume": {"decisions": [{"type": kind} for kind in kinds]}}
            reply = ask_line(process, step)
            if reply is None:
                return None
            process.pending = [call for question in reply.get("interrupts", []) for call in question["value"]["action_requests"]]
            return {"answer": reply["answer"], "pending": process.pending}
        out = process.popen.stdout.read()
        return {"answer": out.removeprefix("RESULT ").removesuffix("\n"), "pending": []} if out else None


def interrupter(run: Run, process: Process, model, step: dict, done: threading.Event) -> threading.Thread | None:
    """Kill the agent when a request arrives, or press Ctrl-C when a file appears."""

    def watch() -> None:
        while not done.wait(0.02):
            if "kill_at_request" in step and model.held.is_set():
                return process.interrupt(signal.SIGKILL)
            if "interrupt_at_file" in step and (run.root / step["interrupt_at_file"]).exists():
                return process.interrupt(signal.SIGINT)
        return None

    if not {"kill_at_request", "interrupt_at_file"} & set(step):
        return None
    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    return thread


def split_times(started: float, wall: float, startup: float, last_reply: float | None) -> tuple[float, float, float]:
    """Startup, work up to the last reply, and teardown; the three add up to wall."""
    ended = wall if last_reply is None else min(wall, max(0.0, last_reply - started))
    startup = min(max(0.0, startup), ended)
    work = max(0.0, ended - startup)
    teardown = max(0.0, wall - startup - work)
    return startup, work, teardown


def perform(side, task, model, *, model_name: str, limit: float) -> tuple[Outcome, dict[str, float]]:
    """Run one task on one side against `model`, a started server. Returns what happened and what it cost."""
    outcome = Outcome()
    started_processes: list[Process] = []
    with tempfile.TemporaryDirectory(prefix="e2e-") as tmp:
        run = Run(Path(tmp).resolve(), task)
        cpu, started, peak = children_cpu(), time.perf_counter(), 0
        for steps in task.processes:
            process = None
            for step in steps:
                if process is None or not side.keeps(task):
                    if process is not None:
                        peak = max(peak, finish(run, process, outcome, limit))
                    process = side.start(run, model.url, model_name, task, step)
                    if process is None:
                        outcome.errors.append(f"cannot do the step {json.dumps(step)}")
                        continue
                    started_processes.append(process)
                guard = threading.Timer(limit, process.interrupt, [signal.SIGKILL])
                guard.start()
                if "kill_at_request" in step:
                    model.hold_at = model.received + step["kill_at_request"]
                done = threading.Event()
                watcher = interrupter(run, process, model, step, done)
                rounds = 0
                reply = side.ask(process, step)
                # A model may ask again after a rejection, so an approval step repeats a few times.
                while reply and reply["pending"] and "decide" in step and rounds < 4:
                    rounds += 1
                    reply = side.ask(process, step)
                done.set()
                guard.cancel()
                if watcher:
                    watcher.join()
                if reply is None and watcher is None:
                    outcome.errors.append(f"no answer to the step {json.dumps(step)}")
                reply = reply or {"answer": None, "pending": []}
                outcome.steps.append(Step(reply["answer"], reply["pending"], run.snapshot()))
            if process is not None:
                peak = max(peak, finish(run, process, outcome, limit))
        wall = time.perf_counter() - started
        # Let what is already exiting go before counting what stayed.
        until = time.monotonic() + 1
        while (left := run.leftovers(reported=False)) and time.monotonic() < until:
            time.sleep(0.05)
        reported = [command for process in started_processes for command in process.reported_leftovers]
        outcome.leftovers = sorted([*reported, *(command for _, command in left)])
        for pid, _ in left:
            os.kill(pid, signal.SIGKILL)
        while len(model.log) < model.received and time.monotonic() < until + 5:
            time.sleep(0.01)
        outcome.files = run.snapshot()
        if run.mcp_log.exists():
            outcome.mcp_calls = [json.loads(line) for line in run.mcp_log.read_text().splitlines()]
        log = sorted(model.log, key=lambda entry: entry["received"])
        if task.timed:
            outcome.times = [
                [
                    round((entry["received"] - started) * 1000, 2),
                    round((entry.get("sent", entry["received"]) - started) * 1000, 2),
                ]
                for entry in log
            ]
        sent = steady(json.dumps([entry["request"] for entry in log]))
        outcome.requests = json.loads(sent.replace(str(run.root), "<root>"))
        ready_spans = []
        connects = getattr(model, "connects", [])
        for process in started_processes:
            ready = process.ready_at
            if ready is None:
                end = process.finished_at or time.perf_counter()
                seen = [when for when in connects if process.started_at <= when <= end]
                ready = min(seen) if seen else end
            ready_spans.append(max(0.0, ready - process.started_at))
        replies = [entry for entry in log if entry.get("sent") is not None]
        last_reply = max((entry["sent"] for entry in replies), default=None)
        startup, work, teardown = split_times(started, wall, sum(ready_spans), last_reply)
        cost = {
            "startup_ms": startup * 1000,
            "work_ms": work * 1000,
            "teardown_ms": teardown * 1000,
            "wall_ms": wall * 1000,
            "cpu_ms": (children_cpu() - cpu) * 1000,
            "rss_mb": peak / 1024,
        }
    replies = [entry["completion"] for entry in log if entry.get("status") == 200]
    cost["turns"] = len(replies)
    cost["tool_calls"] = sum(len(c["message"].get("tool_calls") or []) for r in replies for c in r["choices"])
    cost["tokens"] = sum((r.get("usage") or {}).get("total_tokens", 0) for r in replies)
    return outcome, cost


def finish(run: Run, process: Process, outcome: Outcome, limit: float) -> int:
    process.popen.stdin.close()
    try:
        process.popen.wait(limit)
    except subprocess.TimeoutExpired:
        outcome.errors.append("the agent did not exit")
        process.interrupt(signal.SIGKILL)
        process.popen.wait()
    process.popen.stdout.close()
    if process.popen.returncode and not process.interrupted:
        process.errors.seek(0)
        outcome.errors.append(f"exit code {process.popen.returncode}: {process.errors.read()[-2000:].strip()}")
    process.errors.close()
    if process.leftover_path.exists():
        process.reported_leftovers = [
            line for line in process.leftover_path.read_text(errors="replace").splitlines() if line.strip()
        ]
    process.finished_at = time.perf_counter()
    return process.peak_kb()
