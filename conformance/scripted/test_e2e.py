"""Tests of the end-to-end runner itself: spending limits, the key, checks and finding processes left behind."""

import contextlib
import copy
import dataclasses
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import e2e  # noqa: E402
import live  # noqa: E402
import report  # noqa: E402
import sides  # noqa: E402
import tasks  # noqa: E402
from fake_model import server  # noqa: E402

KEY = "secret-key"
MARKER = "LOCAL-MARKER-NOT-REAL"
RESULTS = HERE / "results/scripted.json"


def recorded(name: str, side: str = "python") -> tuple[tasks.Task, sides.Outcome]:
    data = json.loads(RESULTS.read_text())
    task = next(task for task in tasks.TASKS if task.name == name)
    row = data["tasks"][name][side][0]
    outcome = e2e.unpack(row["outcome"], data["blobs"])
    outcome.times = row.get("times", [])
    return task, outcome


class LiveMode(unittest.TestCase):
    """Against the local server only."""

    def setUp(self) -> None:
        self.task = next(task for task in tasks.TASKS if task.name == "parallel_subagents")
        self.provider = server.start(script=self.task.script, delay=self.task.delay)
        self.addCleanup(self.stop, self.provider)

    def stop(self, model: server.Model) -> None:
        model.shutdown()
        model.server_close()

    def environment(self, calls: int, tokens: int) -> dict[str, str]:
        return {
            "E2E_LIVE_URL": self.provider.url,
            "E2E_LIVE_KEY": KEY,
            "E2E_LIVE_MODEL": "some-model",
            "E2E_LIVE_MAX_CALLS": str(calls),
            "E2E_LIVE_MAX_TOKENS": str(tokens),
        }

    def run_blood(self, calls: int, tokens: int) -> tuple[sides.Outcome, live.Budget]:
        with mock.patch.dict(os.environ, self.environment(calls, tokens)):
            provider = live.from_env(allowed=True)
            proxy = live.start(provider)
            self.addCleanup(self.stop, proxy)
            with tempfile.TemporaryDirectory() as tmp:
                side = sides.Blood(sides.link_commands(Path(tmp, "bin")), sides.install_blood(Path(tmp, "blood")))
                outcome, _ = sides.perform(side, self.task, proxy, model_name="m", limit=60)
        return outcome, provider.budget

    def test_a_task_passes_through_the_proxy(self) -> None:
        outcome, budget = self.run_blood(100, 10_000_000)
        self.assertEqual(tasks.failed(self.task, outcome), [])
        self.assertEqual(budget.calls, len(self.provider.log))
        used = sum(entry["completion"]["usage"]["total_tokens"] for entry in self.provider.log)
        self.assertEqual(budget.tokens, used)
        self.assertEqual({entry["request"]["model"] for entry in self.provider.log}, {"some-model"})
        self.assertTrue(all(entry["request"]["max_completion_tokens"] for entry in self.provider.log))

    def test_the_call_cap_holds_with_parallel_subagents(self) -> None:
        outcome, budget = self.run_blood(3, 10_000_000)
        self.assertTrue(budget.exhausted)
        self.assertEqual(len(self.provider.log), 3)
        self.assertNotEqual(tasks.failed(self.task, outcome), [])

    def test_the_token_cap_stops_a_call_that_could_pass_it(self) -> None:
        _, budget = self.run_blood(100, 1000)
        self.assertTrue(budget.exhausted)
        self.assertEqual(self.provider.log, [])

    def test_reported_usage_over_the_cap_stops_at_once(self) -> None:
        class Huge(server.Model):
            def respond(self, request: dict) -> tuple[int, dict]:
                completion = self.completion(request)
                completion["usage"] = {"prompt_tokens": 900000, "completion_tokens": 99999, "total_tokens": 999999}
                return 200, completion

        upstream = Huge(0, "files", 0, 0.0, script={"hi": ["ok"]})
        threading.Thread(target=upstream.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.stop, upstream)
        provider = live.Provider(upstream.url, KEY, "m", live.Budget(10, 5000), "max_completion_tokens")
        proxy = live.start(provider)
        self.addCleanup(self.stop, proxy)

        def ask() -> urllib.request.Request:
            body = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode()
            return urllib.request.Request(
                f"{proxy.url}/chat/completions", body, {"Content-Type": "application/json"}, method="POST"
            )

        with urllib.request.urlopen(ask()) as reply:
            self.assertEqual(reply.status, 200)
        self.assertTrue(provider.budget.exhausted)
        self.assertEqual(provider.budget.tokens, 999999)
        self.assertGreater(provider.budget.tokens, provider.budget.max_tokens)
        self.assertEqual(len(upstream.log), 1)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(ask())
        self.assertEqual(caught.exception.code, 429)
        self.assertEqual(len(upstream.log), 1)
        self.assertIn("overshoot", e2e.LIVE_NOTE.lower())

    def test_it_refuses_to_start(self) -> None:
        def refused(environment: dict[str, str], *, allowed: bool) -> str:
            with mock.patch.dict(os.environ, environment, clear=True), self.assertRaises(SystemExit) as stop:
                live.from_env(allowed)
            return str(stop.exception)

        good = self.environment(1, 1)
        self.assertIn(live.FLAG, refused(good, allowed=False))
        self.assertIn("E2E_LIVE_MAX_TOKENS", refused({**good, "E2E_LIVE_MAX_TOKENS": ""}, allowed=True))
        self.assertIn("https", refused({**good, "E2E_LIVE_URL": "http://example.com/v1"}, allowed=True))

    def test_the_command_refuses_without_the_flag(self) -> None:
        command = [sys.executable, str(HERE / "run.py"), "--compare", "x", "--live"]
        done = subprocess.run(command, env={**os.environ, **self.environment(9, 9)}, capture_output=True, text=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(live.FLAG, done.stderr)
        self.assertEqual(self.provider.log, [])


class Isolation(unittest.TestCase):
    def test_the_agents_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"E2E_LIVE_KEY": KEY}):
            run = sides.Run(Path(tmp), tasks.TASKS[0])
            commands = sides.link_commands(Path(tmp, "bin"))
            environment = run.env(commands)
            self.assertNotIn(KEY, environment.values())
            find = "command -v python || command -v python3"
            found = subprocess.run(["/bin/sh", "-c", find], env=environment, capture_output=True, text=True)
            self.assertEqual((found.returncode != 0, found.stdout), (True, ""))

    @unittest.skipUnless(sides.isolation_prefix() is not None, "needs unprivileged user and PID namespaces")
    def test_a_shell_command_cannot_read_the_key(self) -> None:
        helper = r'''
import json, sys, tempfile
from pathlib import Path
sys.path[:0] = ["conformance/scripted", "conformance"]
import sides, tasks
with tempfile.TemporaryDirectory() as tmp:
    run = sides.Run(Path(tmp), tasks.TASKS[0])
    out = str(run.root / "probe.txt")
    probe = (
        "out=clean; "
        "name=$(printf 'E2E''_LIVE_KEY'); "
        "if env | grep -q \"^$name=\"; then out=env; fi; "
        "for f in /proc/[0-9]*/environ; do "
        "  if tr '\\0' '\\n' < \"$f\" 2>/dev/null | grep -q \"^$name=\"; then out=proc_environ; fi; "
        "done; "
        "for f in /proc/[0-9]*/cmdline; do "
        "  data=$(tr '\\0' ' ' < \"$f\" 2>/dev/null); "
        "  case \"$data\" in *\"$name\"*) out=proc_cmdline ;; esac; "
        "done; "
        "printf '%s' \"$out\" > " + out
    )
    process = sides.Process(run, ["/bin/sh", "-c", probe], run.env(Path("/usr/bin")), kind="sh")
    process.popen.stdin.close()
    process.popen.stdout.read()
    code = process.popen.wait(20)
    found = Path(out).read_text() if Path(out).exists() else None
    print(json.dumps({"isolated": process.isolated, "code": code, "found": found}))
'''
        done = subprocess.run(
            [sys.executable, "-c", helper],
            env={**os.environ, "E2E_LIVE_KEY": MARKER},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertTrue(result["isolated"])
        self.assertEqual((result["code"], result["found"]), (0, "clean"))
        self.assertNotIn(MARKER, done.stdout)

    def test_live_refuses_shell_tasks_without_isolation(self) -> None:
        provider = live.Provider("http://127.0.0.1:9/v1", KEY, "m", live.Budget(1, 1), "max_completion_tokens")
        shell = next(task for task in tasks.TASKS if "shell" in task.needs)
        other = next(task for task in tasks.TASKS if "shell" not in task.needs)
        with mock.patch.object(sides, "isolation_prefix", return_value=None):
            reason = e2e.live_refusal(shell, provider)
            self.assertIn("isolation", reason)
            self.assertEqual(e2e.live_refusal(other, provider), "")
        with mock.patch.object(sides, "isolation_prefix", return_value=("/usr/bin/unshare",)):
            self.assertEqual(e2e.live_refusal(shell, provider), "")
        self.assertEqual(e2e.live_refusal(shell, None), "")

    def test_the_key_is_redacted_from_everything_written(self) -> None:
        outcome = sides.Outcome(
            steps=[sides.Step(f"answer {MARKER}", [], {"a.txt": f"key {MARKER}\n"})],
            files={"a.txt": f"key {MARKER}\n"},
            requests=[{"messages": [{"role": "user", "content": f"use {MARKER}"}]}],
            mcp_calls=[{"name": "tool", "arguments": {"text": MARKER}}],
            leftovers=[f"sleep 1 # {MARKER}"],
            errors=[f"failed with {MARKER}"],
        )
        redacted = live.redact(outcome, MARKER)
        self.assertIsInstance(redacted, sides.Outcome)
        self.assertNotIn(MARKER, json.dumps(dataclasses.asdict(redacted)))
        data = {"name": "x", "blobs": {"k": f"value {MARKER}"}, "tasks": {"t": {"python": [{"outcome": "k"}]}}}
        written = e2e.dump(live.redact(data, MARKER))
        self.assertNotIn(MARKER, written)
        self.assertIn(live.REDACTED, written)

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "reads /proc")
    def test_a_process_left_behind_is_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = sides.Run(Path(tmp), tasks.TASKS[0])
            self.assertEqual(run.leftovers(), [])
            left = subprocess.Popen(["sleep", "60"], env=run.env(Path("/usr/bin")), start_new_session=True)
            try:
                self.assertEqual([pid for pid, _ in run.leftovers()], [left.pid])
            finally:
                left.kill()
                left.wait()


class Measure(unittest.TestCase):
    def test_report_has_startup_work_and_total_columns(self) -> None:
        def row(startup: float, work: float, wall: float) -> list[dict]:
            cost = {
                "tool_calls": 1,
                "turns": 1,
                "tokens": 1,
                "startup_ms": startup,
                "work_ms": work,
                "wall_ms": wall,
                "cpu_ms": 10,
                "rss_mb": 1.0,
            }
            return [{"failed": [], "cost": cost}]

        data = {
            "name": "x",
            "mode": "live",
            "model": "m",
            "repeat": 1,
            "commit": "0" * 40,
            "upstream": "0" * 40,
            "machine": {"platform": "x", "cpus": 1, "python": "3"},
            "token_note": e2e.LIVE_NOTE,
            "divergence_note": "",
            "stopped": "",
            "tasks": {
                "sample": {
                    "source": "x",
                    "note": "",
                    "missing": [],
                    "divergence": "",
                    "python": row(1000, 2000, 3000),
                    "blood": row(5, 3, 8),
                }
            },
        }
        text = report.render(data)
        self.assertIn("| startup | work | total |", text)
        self.assertIn("1.00 s / 5 ms | 2.00 s / 3 ms | 3.00 s / 8 ms", text)
        self.assertIn("before any model call is answered", text)
        self.assertIn("waiting for the model", text)
        self.assertIn("overshoot", text.lower())

    def test_blood_startup_is_measured_before_model_waiting(self) -> None:
        task = next(task for task in tasks.TASKS if task.name == "multi_file_edit")
        model = server.start(script=task.script, delay=0.2)
        self.addCleanup(lambda: (model.shutdown(), model.server_close()))
        with tempfile.TemporaryDirectory() as tmp:
            side = sides.Blood(sides.link_commands(Path(tmp, "bin")), sides.install_blood(Path(tmp, "blood")))
            outcome, cost = sides.perform(side, task, model, model_name="m", limit=60)
        self.assertEqual(tasks.failed(task, outcome), [])
        self.assertAlmostEqual(cost["startup_ms"] + cost["work_ms"], cost["wall_ms"], places=3)
        self.assertGreaterEqual(cost["work_ms"], 500)
        self.assertLess(cost["startup_ms"], cost["work_ms"])

    @unittest.skipUnless(sides.PYTHON.exists(), "needs the .e2e Python side from --compare")
    def test_python_startup_is_measured_before_work(self) -> None:
        task = next(task for task in tasks.TASKS if task.name == "multi_file_edit")
        model = server.start(script=task.script)
        self.addCleanup(lambda: (model.shutdown(), model.server_close()))
        outcome, cost = sides.perform(sides.Python(sides.SETUP / "bin"), task, model, model_name="m", limit=60)
        self.assertEqual(tasks.failed(task, outcome), [])
        self.assertAlmostEqual(cost["startup_ms"] + cost["work_ms"], cost["wall_ms"], places=3)
        self.assertGreater(cost["startup_ms"], 100)
        self.assertGreater(cost["work_ms"], 0)


class Checks(unittest.TestCase):
    def test_checkpoint_resume_rejects_restart_and_repeated_edits(self) -> None:
        task, good = recorded("checkpoint_resume")
        self.assertEqual(tasks.failed(task, good), [])
        for name in ("restarted from scratch", "started over"):
            bad = copy.deepcopy(good)
            task.wrong[name](bad)
            self.assertIn("finished work was not repeated", tasks.failed(task, bad))
        restarted = copy.deepcopy(good)
        task.wrong["restarted from scratch"](restarted)
        self.assertEqual(tasks.executed(restarted, "edit_file"), len(tasks.LEDGER_FILES) + 2)

    def test_parallel_subagents_require_conversations_and_overlap(self) -> None:
        task, good = recorded("parallel_subagents")
        self.assertEqual(tasks.failed(task, good), [])
        for name in ("no subagent conversations", "subagents did not overlap"):
            bad = copy.deepcopy(good)
            task.wrong[name](bad)
            self.assertNotEqual(tasks.failed(task, bad), [])
        removed = copy.deepcopy(good)
        task.wrong["no subagent conversations"](removed)
        self.assertIn("each subagent had its own conversation", tasks.failed(task, removed))
        sequential = copy.deepcopy(good)
        task.wrong["subagents did not overlap"](sequential)
        self.assertIn("the subagents ran in parallel", tasks.failed(task, sequential))

    def test_file_edit_checks_reject_extra_files(self) -> None:
        for name, extra in (("multi_file_edit", "extra.txt"), ("search_then_edit", "src/extra.py")):
            task, good = recorded(name)
            self.assertEqual(tasks.failed(task, good), [])
            bad = copy.deepcopy(good)
            bad.files[extra] = "junk\n"
            self.assertIn("no other file is there", tasks.failed(task, bad))


if __name__ == "__main__":
    with contextlib.redirect_stdout(io.StringIO()):
        unittest.main()
