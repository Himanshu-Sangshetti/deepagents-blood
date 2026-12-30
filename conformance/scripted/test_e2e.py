"""Tests of the end-to-end runner itself: spending limits, the key, and finding processes left behind."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import live  # noqa: E402
import sides  # noqa: E402
import tasks  # noqa: E402
from fake_model import server  # noqa: E402

KEY = "secret-key"


class LiveMode(unittest.TestCase):
    """Against the local server only."""

    def setUp(self) -> None:
        self.task = next(task for task in tasks.TASKS if task.name == "parallel_subagents")
        self.provider = server.start(script=self.task.script)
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


if __name__ == "__main__":
    with contextlib.redirect_stdout(io.StringIO()):
        unittest.main()
