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

# A package under libs/ sets both: its ids start at tests/, and only its own client's answers count.
PREFIX = os.environ.get("CONFORMANCE_PREFIX", "tests/unit_tests/")
CLIENTS = os.environ.get("CONFORMANCE_CLIENT")
_status: dict[str, str] = {}


def _blood_calls() -> int | None:
    """`None` when real upstream is under test, which is how the inventory is made."""
    if CLIENTS:
        return sum(module.calls() for name in CLIENTS.split(",") if (module := sys.modules.get(name)))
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


def pytest_collection_finish() -> None:
    """Leave imported modules out of later collections, which makes one after every test cheap."""
    gc.collect()
    gc.freeze()


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown() -> None:
    """Report what a test leaked as its own, not against whichever test runs when it is collected.

    pytest keeps the last failure's traceback in `sys.last_*`, and with it that test's locals.
    """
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
