"""Hooks a product implements in its ``conftest.py``."""

from __future__ import annotations

import pytest


@pytest.hookspec
def pytest_suite_reference_noise(database_url: str) -> None:
    """Add extra rows to every reference table of the database at ``database_url``.

    Called once per run with ``--suite-noise``, on the migrated template, before any process
    copies it. The rows must be plausible for the product's schema (its constraints and foreign
    keys), which only the product can know; what they must never be is the rows a test looks up by
    key. A test that counts or ranks across a whole reference table then fails in this run instead
    of on the day real reference data arrives (README: Reference data and footprints).
    """


@pytest.hookspec
def pytest_suite_outbound_channels() -> list[tuple[str, str]]:
    """Every channel the product's stand sends through, as ``(name, address)``.

    For example ``[("mail", "smtp://127.0.0.1:1025"), ("push", "http://localhost:9100")]``, read
    from the settings the second process (the engine, a worker) really uses, not from the test's own
    copy. Called once per run; the run refuses to start when an address is not local
    (README: Providers and the network).
    """
    return []


@pytest.hookspec
def pytest_suite_reset_state() -> None:
    """Put back state a test may have left in the process: caches, rate limiters, singletons.

    Called after the teardown of every test, in every process, whether the test passed or not.
    Without it, a limiter one test filled fails a later test, and only when the order changes —
    under parallel workers, or when a test is added (README: The process around a test).
    """


@pytest.hookspec(firstresult=True)
def pytest_suite_migration_rows(
    revision: str, table: str, serial: int
) -> list[dict[str, object]] | None:
    """The rows to put into ``table`` (``schema.table``) at ``revision`` in the migration check.

    Asked once per table each time the check fills it, before it generates a row. ``None`` lets the
    check generate one. A list gives the rows: each overrides the generated values of the columns it
    names, and the columns it leaves out are generated. A value is anything psycopg can send; it is
    cast to the column's type. ``serial`` is never the same twice in one walk, for unique values of
    the product's own. For tables the generator cannot fill — a check constraint, an enum with a
    meaning, a row other rows depend on (README: The migration check).
    """
    return None
