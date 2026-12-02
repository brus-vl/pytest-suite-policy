"""A test that hangs fails with its name instead of hanging the run.

See "Time budgets and hangs" in the README.

The time budget is checked after a test returns, so a test that never returns escapes it: the CI
job is cut off by its own timeout, the report never prints, and the run can even look like one that
ran nothing. So every phase of a test — setup, call, teardown — runs under a hard limit: the kind's
budget (or the test's ``slow(max_seconds)``) times ``suite_hang_factor``, and never under
:data:`HANG_FLOOR` seconds. Past it, :class:`TestHung` is raised in the test, and the test fails
with the limit in the message even when the code under test caught it.

If the code swallows the interruption and keeps hanging, a second line holds:
``faulthandler`` prints every thread's stack and ends the process :data:`BACKSTOP` seconds later, so
the run stops with the test's frame in its output rather than at the CI's timeout. The stack goes to
a copy of the process's standard error taken when the plugin loads, before pytest starts capturing
output; a dump into the capture would be lost with the process.

The limit uses ``SIGALRM``, which exists on Unix and only in the main thread; elsewhere the guard is
off and the report says so.
"""

from __future__ import annotations

import faulthandler
import os
import signal
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType
from typing import TextIO

import pytest

from suite_policy.run import LIMIT, settings_of

HANG_FLOOR = 30.0
BACKSTOP = 15.0
_HUNG = pytest.StashKey[list[str]]()


def _uncaptured_stderr() -> TextIO:
    try:
        return os.fdopen(os.dup(2), "w")
    except OSError:
        return sys.stderr


_STDERR = _uncaptured_stderr()


class TestHung(RuntimeError):
    """A phase of a test ran past its hard limit.

    A ``RuntimeError`` rather than a ``TimeoutError``, so code that retries on timeouts cannot take
    it for an ordinary failure and try again.
    """

    __test__ = False


def refuse_timeout_plugin(config: pytest.Config) -> None:
    """pytest-timeout's signal method arms the same SIGALRM; each would cancel the other's alarm."""
    if config.pluginmanager.hasplugin("timeout"):
        raise pytest.UsageError(
            "suite-policy: pytest-timeout is installed. The package interrupts a hanging test "
            "itself (suite_hang_factor; README: Time budgets and hangs), and both use SIGALRM, "
            "so each would silently cancel the other's limit; remove the plugin."
        )


def available() -> bool:
    return hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread()


def hard_limit(item: pytest.Item) -> float:
    limits = [value for name, value in item.user_properties if name == LIMIT]
    budget = float(limits[-1]) if limits and isinstance(limits[-1], int | float) else 0.0
    return max(HANG_FLOOR, budget * settings_of(item.config).hang_factor)


def _message(phase: str, limit: float) -> str:
    return (
        f"suite-policy: the {phase} of this test ran past its hard limit of {limit:g}s "
        "(the kind's budget times suite_hang_factor, at least "
        f"{HANG_FLOOR:g}s) and was interrupted. A test that waits for something that never "
        "comes hangs the whole run; find what it waits for (README: Time budgets and hangs)."
    )


@contextmanager
def _limited(phase: str, limit: float, hung: list[str]) -> Iterator[None]:
    def interrupt(signum: int, frame: FrameType | None) -> None:
        hung.append(phase)
        raise TestHung(_message(phase, limit))

    previous = signal.signal(signal.SIGALRM, interrupt)
    signal.setitimer(signal.ITIMER_REAL, limit)
    faulthandler.dump_traceback_later(limit + BACKSTOP, exit=True, file=_STDERR)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        faulthandler.cancel_dump_traceback_later()
        signal.signal(signal.SIGALRM, previous)


def _phase(item: pytest.Item, phase: str) -> Iterator[None]:
    if not available():
        yield
        return
    limit = hard_limit(item)
    hung = item.stash.setdefault(_HUNG, [])
    already = len(hung)
    with _limited(phase, limit, hung):
        yield
    if len(hung) > already:
        # The code under test may have caught the interruption; the test fails all the same.
        pytest.fail(_message(phase, limit), pytrace=False)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Iterator[None]:
    yield from _phase(item, "setup")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    yield from _phase(item, "call")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    yield from _phase(item, "teardown")
