"""The stairway's database is named so the stale cleanup recognises it (criterion 10)."""

from __future__ import annotations

import pytest
from alembic_projects import SAFE_LINEAR, make_suite
from postgres_server import BASE_NAME, databases, execute

from suite_policy.database import (
    IDENTIFIER_LIMIT,
    new_run_id,
    own_database_name,
    stale_names,
)

NOW = 1_700_000_000.0


@pytest.mark.unit
def test_the_stale_cleanup_recognises_the_database_of_the_stairway_by_the_same_age_rule() -> None:
    old = new_run_id(now=NOW - 7 * 3600)
    fresh = new_run_id(now=NOW - 3600)
    names = [
        f"shop_test_{old}_gw0_mig1",
        f"shop_test_{old}_main_mig1",
        f"shop_test_{fresh}_gw1_mig1",  # younger than the limit
        f"other_test_{old}_gw0_mig1",  # another product's
        f"shop_test_{old}_gw0_mig3",  # not a name the package gives
        f"shop_test_{old}_mig1",  # no process
        f"shop_test_{old}_gw0_mig1_copy",  # something else that starts like one
    ]

    assert stale_names(names, "shop_test", NOW, hours=6) == [names[0], names[1]]


@pytest.mark.unit
def test_a_shortened_base_keeps_the_suffix_of_the_stairway_and_is_still_recognised() -> None:
    old = new_run_id(now=NOW - 7 * 3600)
    base = "y" * 80
    name = own_database_name(base, old, "gw12_mig1")

    assert len(name.encode()) == IDENTIFIER_LIMIT
    assert name.endswith(f"_{old}_gw12_mig1")
    assert stale_names([name], base, NOW, hours=6) == [name]


@pytest.mark.integration
def test_a_stairway_database_left_by_a_killed_run_is_dropped_by_age(
    with_urls: pytest.Pytester,
) -> None:
    old = new_run_id(now=1_000_000_000)
    stale = [
        own_database_name(BASE_NAME, old, "main_mig1"),
        own_database_name(BASE_NAME, old, "gw1_mig1"),
    ]
    kept = [
        own_database_name(BASE_NAME, new_run_id(), "main_mig1"),  # younger than the limit
        own_database_name("another_product", old, "main_mig1"),  # another product's
        own_database_name(BASE_NAME, old, "main_mig1") + "_copy",
    ]
    for name in (*stale, *kept):
        execute(f'CREATE DATABASE "{name}"')
    try:
        with_urls.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
        result = with_urls.runpytest_subprocess()
        present = databases()
        assert not [name for name in stale if name in present]
        assert all(name in present for name in kept)
        dropped = [line for line in result.outlines if line.startswith("dropped ")]
        assert len(dropped) == 1
        assert all(name in dropped[0] for name in stale)
    finally:
        for name in (*stale, *kept):
            execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.mark.integration
def test_a_run_of_the_stairway_leaves_no_database_the_cleanup_would_have_to_drop(
    with_urls: pytest.Pytester,
) -> None:
    before = databases()
    make_suite(with_urls, SAFE_LINEAR)

    result = with_urls.runpytest_subprocess("alembic.ini::stairway")

    result.assert_outcomes(passed=1)
    assert not [name for name in databases() - before if name.endswith("_mig1")]
