"""Pytest plugin: one status per upstream test, written as JSON.

    pass      the test passed and Blood answered at least one call during it
    vacuous   the test passed without reaching Blood, so it says nothing about the port
    fail      anything else, including a file that could not be collected
    skip      upstream skips the test on this machine
"""

from __future__ import annotations

import gc
import json
import os
import sys
from pathlib import Path

import pytest

PREFIX = "tests/unit_tests/"
_status: dict[str, str] = {}


def _blood_calls() -> int | None:
    """`None` when real upstream is under test, which is how the inventory is made."""
    module = sys.modules.get("deepagents._blood")
    return module.calls() if module else None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item):
    before = _blood_calls()
    try:
        return (yield)
    finally:
        after = _blood_calls()
        reached = before is None or after > before
        # user_properties travel from xdist workers to the controller.
        item.user_properties.append(("blood", reached))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    # pytest keeps the last failed call's traceback in sys.last_*, which pins the
    # test's locals until the next test starts. Drop it and collect garbage now so
    # resources leaked by a test are reported during that test's teardown instead
    # of being charged to whichever test runs next in this worker.
    for name in ("last_type", "last_value", "last_traceback", "last_exc"):
        if hasattr(sys, name):
            delattr(sys, name)
    gc.collect()


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    test = report.nodeid.removeprefix(PREFIX)
    if report.when == "call" and report.passed:
        reached = dict(report.user_properties).get("blood", False)
        _status.setdefault(test, "pass" if reached else "vacuous")
    elif report.skipped:
        _status[test] = "skip"
    elif report.failed:
        _status[test] = "fail"


def pytest_sessionfinish(session: pytest.Session) -> None:
    target = os.environ.get("CONFORMANCE_RESULTS")
    if target and not hasattr(session.config, "workerinput"):
        Path(target).write_text(json.dumps(_status))
