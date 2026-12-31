#!/usr/bin/env python3
"""`deepagents "task"`, `--help`, `--version`, flags and friendly errors, against the scripted model.

Black box: only the built binary, a temporary directory and `conformance/fake_model`.
`deepagents run` keeps its environment-driven contract, checked here for the RESULT line and its error text.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "conformance")]

from fake_model import server  # noqa: E402

BIN = str(REPO / "deepagents")
VERSION = json.loads((REPO / "conformance/upstream.json").read_text())["version"]
CLEAN = {"ROOT", "MODEL", "URL", "API_KEY", "PROMPT", "EVENTS", "STREAM", "TODOS", "EXECUTE", "THREAD", "SYSTEM_PROMPT",
         "THREAD_ID", "CHECKPOINTS", "RUBRIC", "MEMORY", "SKILLS", "CONFIG_FILE", "MCP_FILE", "TOOLS_FILE",
         "ASYNC_SUBAGENTS_FILE", "CONTEXT_WINDOW", "INTERRUPT_ON"}
FAILURES: list[str] = []


def run(args: list[str], *, cwd: str, stdin: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if k not in CLEAN}
    clean.update(env or {})
    return subprocess.run([BIN, *args], cwd=cwd, input=stdin, capture_output=True, text=True, env=clean, timeout=60)


def check(name: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"ok   {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL {name}: {detail}")


def last_request(model: server.Model) -> dict:
    with model.lock:
        return model.log[-1]["request"]


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Unauthorised(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = threading.Lock()
        self.refused = 0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.refused += 1
        body = json.dumps({"error": {"message": "that key is not valid"}}).encode()
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> int:
    model = server.start("files")
    good = model.url + "/chat/completions"
    with tempfile.TemporaryDirectory() as root:
        for flag in ("--help", "-h", "help"):
            r = run([flag], cwd=root)
            text = r.stdout
            check(f"{flag} exits 0", r.returncode == 0, f"{r.returncode} {r.stderr}")
            check(f"{flag} shows usage and options",
                  'deepagents "do this task"' in text and "--model" in text and "--version" in text and "MODEL" in text, text[:300])
            check(f"{flag} has no traceback", "Traceback" not in r.stderr and "Traceback" not in r.stdout)

        for flag in ("--version", "-V", "version"):
            r = run([flag], cwd=root)
            check(f"{flag} prints the version", r.returncode == 0 and r.stdout == f"deepagents {VERSION}\n", f"{r.returncode} {r.stdout!r}")

        r = run([], cwd=root)
        check("no arguments is a usage error", r.returncode == 2 and "no task given" in r.stderr and "deepagents --help" in r.stderr, f"{r.returncode} {r.stderr!r}")
        r = run(["--wat"], cwd=root)
        check("unknown option is named", r.returncode == 2 and "unknown option '--wat'" in r.stderr and "Traceback" not in r.stderr, f"{r.returncode} {r.stderr!r}")
        r = run(["--model"], cwd=root)
        check("a missing value is named", r.returncode == 2 and "option '--model' needs a value" in r.stderr, f"{r.returncode} {r.stderr!r}")
        r = run(["--stream=1", "go"], cwd=root)
        check("a switch refuses a value", r.returncode == 2 and "takes no value" in r.stderr, f"{r.returncode} {r.stderr!r}")
        r = run(["run", "a task"], cwd=root)
        check("run refuses a positional task", r.returncode == 2 and "run takes options" in r.stderr, f"{r.returncode} {r.stderr!r}")

        r = run(["--url", good, "--dir", root, "write a note"], cwd=root)
        check("a task prints its answer", r.returncode == 0 and r.stdout == "finished\n" and r.stderr == "", f"{r.returncode} {r.stdout!r} {r.stderr!r}")
        check("a task runs the tools", (Path(root) / "notes.txt").read_text() == "hi blood\n", (Path(root) / "notes.txt").exists())
        check("the request names the task", any(m.get("role") == "user" and "write a note" in str(m.get("content")) for m in last_request(model)["messages"]))

        env_root = tempfile.mkdtemp(dir=root)
        r = run(["go"], cwd=root, env={"URL": good, "ROOT": env_root, "MODEL": "gpt-4.1-mini"})
        check("the environment still configures a task", r.returncode == 0 and r.stdout == "finished\n" and (Path(env_root) / "notes.txt").exists(), f"{r.returncode} {r.stdout!r} {r.stderr!r}")

        r = run(["--url", good, "-m", "gpt-4.1-mini", "go"], cwd=root,
                env={"URL": f"http://127.0.0.1:{closed_port()}/v1/chat/completions", "MODEL": "not-a-real-model", "ROOT": root})
        check("flags beat the environment", r.returncode == 0 and r.stdout == "finished\n" and last_request(model).get("model") == "gpt-4.1-mini", f"{r.returncode} {r.stdout!r} {r.stderr!r} {last_request(model).get('model')}")

        r = run(["--url", good, "--dir", root, "--system-prompt", "Be brief.", "go"], cwd=root)
        first = last_request(model)["messages"][0]
        check("--system-prompt starts the conversation", r.returncode == 0 and first == {"role": "system", "content": "Be brief."}, f"{r.returncode} {first!r}")
        r = run(["--url", good, "--dir", root, "go"], cwd=root, env={"SYSTEM_PROMPT": "From the variable."})
        first = last_request(model)["messages"][0]
        check("SYSTEM_PROMPT does the same", r.returncode == 0 and first == {"role": "system", "content": "From the variable."}, f"{r.returncode} {first!r}")

        Path(root, "AGENTS.md").write_text("Project memory marker: zebra.\n")
        r = run(["--url", good, "--dir", root, "--memory", "/AGENTS.md", "go"], cwd=root)
        system = last_request(model)["messages"][0]
        check("--memory loads a file into the prompt", r.returncode == 0 and "zebra" in str(system.get("content")), f"{r.returncode} {str(system)[:300]}")

        r = run(["--url", good, "--dir", root, "--todos", "go"], cwd=root)
        names = [t["function"]["name"] for t in last_request(model).get("tools", [])]
        check("--todos offers write_todos", r.returncode == 0 and "write_todos" in names, f"{r.returncode} {names}")
        r = run(["--url", good, "--dir", root, "go"], cwd=root)
        names = [t["function"]["name"] for t in last_request(model).get("tools", [])]
        check("a plain task offers no todos", r.returncode == 0 and "write_todos" not in names, f"{r.returncode} {names}")

        r = run(["--url", good, "--dir", root, "--events", "updates", "go"], cwd=root)
        lines = r.stdout.splitlines()
        check("--events prints JSON lines before the answer",
              r.returncode == 0 and len(lines) > 1 and lines[-1] == "finished"
              and all(json.loads(line).get("event") == "updates" for line in lines[:-1] if not line.startswith("deepagents:")),
              f"{r.returncode} {lines[:2]} {lines[-1:]!r}")

        r = run(["--url", good, "--dir", root, "--thread"], cwd=root, stdin='{"say": "hello"}\n')
        lines = r.stdout.splitlines()
        check("--thread answers JSON lines", r.returncode == 0 and lines and json.loads(lines[-1]) == {"answer": "finished"}, f"{r.returncode} {r.stdout!r} {r.stderr!r}")
        r = run(["--thread"], cwd=root, env={"URL": good, "INTERRUPT_ON": "{}"}, stdin='{"say":"hello"}\n')
        check("--thread satisfies INTERRUPT_ON", r.returncode == 0 and json.loads(r.stdout) == {"answer": "finished"}, r.stderr)
        policy = Path(root, "permissions.json")
        policy.write_text(json.dumps({"permissions": [{"operations": ["write"], "paths": ["/**"], "mode": "interrupt"}]}))
        r = run(["run", "--thread", "--config", str(policy)], cwd=root, env={"URL": good}, stdin='{"say":"hello"}\n')
        check("--thread allows permission questions", r.returncode == 0 and json.loads(r.stdout).get("interrupts"), r.stderr)
        r = run(["run", "--no-thread"], cwd=root, env={"URL": good, "THREAD": "1", "INTERRUPT_ON": "{}"})
        check("--no-thread rejects interrupt settings", r.returncode == 2 and "INTERRUPT_ON" in r.stderr, r.stderr)

        r = run(["--url", good, "--dir", root, "--prompt", "asked by flag"], cwd=root)
        check("--prompt gives the task", r.returncode == 0 and r.stdout == "finished\n" and any("asked by flag" in str(m.get("content")) for m in last_request(model)["messages"]), f"{r.returncode} {r.stdout!r}")
        r = run(["--url", good, "--dir", root, "--", "run"], cwd=root)
        check("-- makes a reserved word a task", r.returncode == 0 and r.stdout == "finished\n" and any(m.get("role") == "user" and str(m.get("content")).strip() == "run" for m in last_request(model)["messages"]), f"{r.returncode} {r.stdout!r} {r.stderr!r}")

        bad = f"http://127.0.0.1:{closed_port()}/v1/chat/completions"
        r = run(["--url", bad + "?token=dummy-placeholder", "go"], cwd=root)
        check("connection errors omit URL credentials", r.returncode == 1 and "cannot reach" in r.stderr
              and "dummy-placeholder" not in r.stderr and "?token" not in r.stderr)
        r = run(["go"], cwd=root, env={"URL": bad.replace("://", "://username:dummy-placeholder@")})
        check("invalid endpoint errors omit URL userinfo", r.returncode == 1 and "--url" in r.stderr
              and "dummy-placeholder" not in r.stderr and "username" not in r.stderr)
        r = run(["--url", bad, "--dir", root, "go"], cwd=root)
        check("an unreachable model reads as a sentence",
              r.returncode == 1 and "cannot reach the model at" in r.stderr and "--url or URL" in r.stderr
              and "Traceback" not in r.stderr and "ConnectionError" not in r.stderr, f"{r.returncode} {r.stderr!r}")
        r = run(["--url", "http://other.example/v1/chat/completions", "--api-key", "sk-secret", "--dir", root, "go"], cwd=root)
        check("a key is refused for plain http elsewhere",
              r.returncode == 2 and "https" in r.stderr and "sk-secret" not in r.stderr, f"{r.returncode} {r.stderr!r}")

        denied = Unauthorised()
        threading.Thread(target=denied.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        r = run(["--url", f"http://127.0.0.1:{denied.server_port}/v1/chat/completions", "--dir", root, "go"], cwd=root)
        denied.shutdown()
        check("a refused key reads as a sentence",
              r.returncode == 1 and "refused the API key" in r.stderr and "--api-key or API_KEY" in r.stderr
              and "Traceback" not in r.stderr, f"{r.returncode} {r.stderr!r}")

        r = run(["--url", good, "--dir", root, "go"], cwd=root, env={"EVENTS": "not-a-mode"})
        check("a bad EVENTS names the setting", r.returncode == 2 and "no kind of event named 'not-a-mode'" in r.stderr and "Traceback" not in r.stderr, f"{r.returncode} {r.stderr!r}")
        r = run(["--url", good, "--dir", root, "--config", str(Path(root) / "absent.json"), "go"], cwd=root)
        check("a missing --config is named", r.returncode == 2 and "cannot read --config" in r.stderr, f"{r.returncode} {r.stderr!r}")

        for name in ("CONFIG_FILE", "TOOLS_FILE", "ASYNC_SUBAGENTS_FILE", "MCP_FILE"):
            empty_root = tempfile.mkdtemp(dir=root)
            before = model.received
            r = run(["run"], cwd=empty_root, env={"URL": good, name: ""})
            check(f"empty {name} fails before model or tool use", r.returncode == 2 and f"cannot read {name}" in r.stderr
                  and model.received == before and not Path(empty_root, "notes.txt").exists(), r.stderr)

        run_root = tempfile.mkdtemp(dir=root)
        r = run(["run", "--prompt", "new"], cwd=run_root, env={"URL": good, "PROMPT": "old"})
        check("run --prompt overrides PROMPT", r.returncode == 0 and
              [m["content"] for m in last_request(model)["messages"] if m["role"] == "user"] == ["new"], r.stderr)
        r = run(["run"], cwd=root, env={"URL": good, "ROOT": run_root, "PROMPT": "go"})
        check("run keeps its RESULT line", r.returncode == 0 and r.stdout == "RESULT finished\n" and (Path(run_root) / "notes.txt").exists(), f"{r.returncode} {r.stdout!r} {r.stderr!r}")
        r = run(["run", "--url", good, "--dir", run_root, "--todos"], cwd=root, env={"PROMPT": "go"})
        names = [t["function"]["name"] for t in last_request(model).get("tools", [])]
        check("flags also reach run", r.returncode == 0 and r.stdout == "RESULT finished\n" and "write_todos" in names, f"{r.returncode} {r.stdout!r} {r.stderr!r} {names}")
        r = run(["run"], cwd=root, env={"URL": bad, "ROOT": run_root, "PROMPT": "go"})
        check("run keeps its own error text", r.returncode == 1 and r.stderr == "deepagents: OpenAIConnectionError: Connection error.\n", f"{r.returncode} {r.stderr!r}")

    if FAILURES:
        print(f"\n{len(FAILURES)} failed: {', '.join(FAILURES)}")
        return 1
    print("\nall cli checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
