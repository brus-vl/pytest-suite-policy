"""Real waiting refused in the kinds that must not wait.

See "The process around a test" in the README.

A test of a retry or an expiry moves an injected clock; it never sleeps. A linter can forbid direct
calls in the product's code, but it cannot see a library that sleeps inside itself (a retry
decorator, a client's backoff). So during the setup, call and teardown of a ``unit``,
``application`` or ``contract`` test, ``time.sleep`` and ``asyncio.sleep`` with a pause above zero
raise :class:`RealWaitRefused`, and the test fails even when the code under test swallowed it.

``asyncio.sleep(0)`` stays allowed: it yields to the event loop and waits for nothing. A name bound
before the test (``from time import sleep``) keeps the real function; a linter is the tool for
that, and the time budget catches what slips past both.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from suite_policy.run import KIND, settings_of

_WAITED = pytest.StashKey[list[str]]()


class RealWaitRefused(RuntimeError):
    """Code under test waited for real in a kind that must move a clock instead.

    A ``RuntimeError`` rather than an ``OSError`` or a ``TimeoutError``, so retry code that catches
    those cannot take it for an ordinary failure and try again.
    """


def _message(kind: str, call: str) -> str:
    return (
        f"suite-policy: {call} in a {kind} test. Real waiting is refused here: inject the "
        "sleeper and the clock and move them in the test. If a "
        "library waits inside itself, give it the injected sleeper or test it in `integration`."
    )


@contextmanager
def _refused(kind: str, waited: list[str]) -> Iterator[None]:
    real_sleep = time.sleep
    real_async_sleep = asyncio.sleep

    def sleep(seconds: float) -> None:
        if seconds > 0:
            call = f"time.sleep({seconds!r})"
            waited.append(call)
            raise RealWaitRefused(_message(kind, call))
        real_sleep(seconds)

    def async_sleep(delay: float, result: object = None) -> Coroutine[object, object, object]:
        if delay > 0:
            call = f"asyncio.sleep({delay!r})"
            waited.append(call)
            raise RealWaitRefused(_message(kind, call))
        return real_async_sleep(delay, result)

    patched: list[tuple[object, str, Callable[..., Any]]] = [
        (time, "sleep", sleep),
        (asyncio, "sleep", async_sleep),
        (asyncio.tasks, "sleep", async_sleep),
    ]
    originals = [(owner, name, getattr(owner, name)) for owner, name, _ in patched]
    for owner, name, replacement in patched:
        setattr(owner, name, replacement)
    try:
        yield
    finally:
        for owner, name, original in originals:
            setattr(owner, name, original)


def _guarded(item: pytest.Item) -> str:
    kind = item.stash.get(KIND, "")
    return kind if kind in settings_of(item.config).sleep_guard_kinds else ""


def _phase(item: pytest.Item) -> Iterator[None]:
    kind = _guarded(item)
    if not kind:
        yield
        return
    waited = item.stash.setdefault(_WAITED, [])
    already = len(waited)
    with _refused(kind, waited):
        yield
    if len(waited) > already:
        # The code under test may have caught the refusal; the test fails all the same.
        pytest.fail(_message(kind, waited[already]), pytrace=False)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Iterator[None]:
    yield from _phase(item)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    yield from _phase(item)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    yield from _phase(item)
