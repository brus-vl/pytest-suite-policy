"""Every machine runs the tests in the same process surroundings.

See "The process around a test" in the README.

A test that reads the developer's environment depends on whose shell started it: it talks to their
database, picks up their keys, and passes on one machine only. A clock zone or a locale that differs
between a laptop and CI makes date and text code pass in one place and fail in the other. And state
a test leaves in the process — a cache, a rate limiter, a singleton — fails a later test, often
only when the order changes under parallel workers.

So before the product's ``conftest.py`` is imported, the package:

- removes every environment variable whose name starts with one of ``suite_env_prefixes`` — the
  product's own variables, so only what the suite sets reaches the tests. The setting is required;
  a product that reads no environment of its own writes ``none``, and the report says so;
- pins the clock zone (``suite_timezone``, ``Pacific/Chatham`` by default: +12:45 or +13:45 with
  summer time, so code that assumes UTC, a whole-hour offset or one date for "today" fails here
  rather than in the evening of a user far from UTC) for the process, its subprocesses and libpq
  connections (``PGTZ``);
- pins the locale (``suite_locale``, ``C.UTF-8`` by default).

After every test, the product's ``pytest_suite_reset_state()`` hooks run, so state a test left in
the process is gone before the next one. The environment, zone and locale are put back when the
run ends, which matters to a run started inside another (pytester).
"""

from __future__ import annotations

import locale
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

ENV_PREFIXES = "suite_env_prefixes"
TIMEZONE = "suite_timezone"
LOCALE = "suite_locale"
DEFAULT_TIMEZONE = "Pacific/Chatham"
DEFAULT_LOCALE = "C.UTF-8"
NONE = "none"

# What the process itself needs, and what the package reads; a prefix that would remove one of
# these is refused rather than obeyed.
PROTECTED = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "PWD",
    "TMPDIR",
    "TMP",
    "TEMP",
    "TERM",
    "LANG",
    "LC_",
    "TZ",
    "PGTZ",
    "CI",
    "VIRTUAL_ENV",
    "PYTHON",
    "PYTEST_",
    "SUITE_",
)


@dataclass(frozen=True)
class Surroundings:
    """What this process was given, for the report."""

    prefixes: tuple[str, ...]
    removed: tuple[str, ...]
    timezone: str
    locale: str


@dataclass
class _Original:
    environment: dict[str, str | None]
    locale: str


SURROUNDINGS = pytest.StashKey[Surroundings]()
_ORIGINAL = pytest.StashKey[_Original]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini(
        ENV_PREFIXES,
        "Names or name prefixes of the product's environment variables, removed before the "
        "suite starts; required, `none` for a product that reads no environment of its own",
        "linelist",
    )
    parser.addini(TIMEZONE, "Clock zone of the test process", "string", default=DEFAULT_TIMEZONE)
    parser.addini(LOCALE, "Locale of the test process", "string", default=DEFAULT_LOCALE)


def _prefixes(config: pytest.Config) -> tuple[str, ...]:
    value = config.getini(ENV_PREFIXES)
    assert isinstance(value, list)
    prefixes = tuple(str(item).strip() for item in value if str(item).strip())
    if not prefixes:
        raise pytest.UsageError(
            "suite-policy: suite_env_prefixes is not set. Name the prefix of the product's "
            "environment variables (for example `MYAPP_`), or their full names, so a developer's "
            "shell and .env cannot reach the tests (README: The process around a test). A product "
            "that reads no environment of its own writes `suite_env_prefixes = none`, and the "
            "report says so."
        )
    if prefixes == (NONE,):
        return ()
    for prefix in prefixes:
        clash = [name for name in PROTECTED if name.startswith(prefix) or prefix.startswith(name)]
        if clash:
            raise pytest.UsageError(
                f"suite-policy: suite_env_prefixes: {prefix!r} would remove {clash[0]}, which the "
                "process or the package needs; name the product's own variables more narrowly"
            )
    return prefixes


def _check_zone(name: str) -> None:
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise pytest.UsageError(f"suite-policy: suite_timezone: no zone {name!r}") from error
    if not hasattr(time, "tzset"):
        return
    now = datetime.now(UTC)
    expected = now.astimezone(zone).utcoffset()
    offset = time.localtime(now.timestamp()).tm_gmtoff
    if expected is None or offset != int(expected.total_seconds()):
        raise pytest.UsageError(
            f"suite-policy: suite_timezone: the system clock has no zone data for {name!r} and "
            "would run in UTC instead; install the zone data (tzdata) on this machine"
        )


def _pin(config: pytest.Config) -> Surroundings:
    prefixes = _prefixes(config)
    zone = str(config.getini(TIMEZONE)).strip() or DEFAULT_TIMEZONE
    wanted_locale = str(config.getini(LOCALE)).strip() or DEFAULT_LOCALE

    removed = tuple(
        sorted(name for name in os.environ if any(name.startswith(p) for p in prefixes))
    )
    changed = (*removed, "TZ", "PGTZ", "LC_ALL", "LANG")
    original = _Original(
        environment={name: os.environ.get(name) for name in changed},
        locale=locale.setlocale(locale.LC_ALL),
    )
    config.stash[_ORIGINAL] = original
    for name in removed:
        del os.environ[name]

    os.environ["TZ"] = zone
    os.environ["PGTZ"] = zone
    if hasattr(time, "tzset"):
        time.tzset()
    _check_zone(zone)

    os.environ["LC_ALL"] = wanted_locale
    os.environ["LANG"] = wanted_locale
    try:
        locale.setlocale(locale.LC_ALL, wanted_locale)
    except locale.Error as error:
        raise pytest.UsageError(
            f"suite-policy: suite_locale: this machine has no locale {wanted_locale!r}; install "
            "it or name one it has"
        ) from error
    return Surroundings(prefixes=prefixes, removed=removed, timezone=zone, locale=wanted_locale)


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    """Runs before the product's conftest.py is imported, so its import sees the pinned process."""
    try:
        early_config.stash[SURROUNDINGS] = _pin(early_config)
    except pytest.UsageError:
        _restore(early_config)
        raise


def _restore(config: pytest.Config) -> None:
    original = config.stash.get(_ORIGINAL, None)
    if original is None:
        return
    del config.stash[_ORIGINAL]
    for name, value in original.environment.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    if hasattr(time, "tzset"):
        time.tzset()
    locale.setlocale(locale.LC_ALL, original.locale)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    _restore(config)


def reset_hooks(config: pytest.Config) -> int:
    return len(config.hook.pytest_suite_reset_state.get_hookimpls())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    try:
        return (yield)
    finally:
        item.config.hook.pytest_suite_reset_state()


def summary_lines(config: pytest.Config) -> Iterator[str]:
    surroundings = config.stash.get(SURROUNDINGS, None)
    if surroundings is None:
        return
    if surroundings.prefixes:
        yield (
            f"environment: {len(surroundings.removed)} variables starting with "
            f"{', '.join(surroundings.prefixes)} removed before the suite started"
        )
    else:
        yield (
            "DEVIATION: suite_env_prefixes = none, the product declares no environment of its "
            "own; whatever the shell that started the run holds reaches the tests"
        )
    yield (
        f"zone {surroundings.timezone} (process and PGTZ), locale {surroundings.locale}; "
        f"state reset after every test by {reset_hooks(config)} product hooks"
    )
