"""``models_match`` walks the chain in a database of its own, found through ``env.py``.

The database is made next to the process's own, named after it with ``_mig2``, and dropped when the
test is over, whatever came of it. Alembic runs in a second process that gets the database through
the variables, the settings module or the ini file the product's ``env.py`` happens to read.

An inner suite is run for each case; ``witness.jsonl`` (``alembic_projects``) says where and how the
revisions ran.
"""

from __future__ import annotations

import os
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic_projects import (
    ADD_COLOR,
    COPY_THE_URL,
    CREATE_WIDGETS,
    LOWER_THE_HANG_FLOOR,
    MODELS_WITH_COLOR,
    RECORD_OWN_DATABASE,
    RECORD_THE_STATE,
    VARIANTS,
    WITHOUT_STAIRWAY,
    Rev,
    check_deviations,
    env_source,
    failures,
    make_suite,
    own_database_of,
    report_lines,
    says_may_skip,
    says_not_compared,
    says_off,
    state_of_run,
    with_password,
)
from postgres_server import BASE, BASE_NAME, databases, execute

from suite_policy.database import DatabaseUrl, new_run_id, own_database_name

pytestmark = pytest.mark.integration

LINEAR = (CREATE_WIDGETS, ADD_COLOR)
CHECK_DATABASE = re.compile(rf"^{BASE_NAME}_t[0-9a-z]+_[0-9a-f]{{4}}_(?:main|gw\d+)_mig2$")
CHECK_DATABASE_IN_TEXT = re.compile(rf"{BASE_NAME}_t[0-9a-z]+_[0-9a-f]{{4}}_main_mig2")


def _named_in(text: str, name: str) -> bool:
    """``name`` as a whole name: the check's database is the own one with ``_mig2`` after it."""
    return re.search(re.escape(name) + r"(?![\w])", text) is not None


@pytest.fixture
def decoy(server: None) -> Iterator[DatabaseUrl]:
    """A database of the test's own that an ``env.py`` may wrongly connect to."""
    name = f"suite_policy_decoy_{uuid.uuid4().hex}"
    execute(f'CREATE DATABASE "{name}"')
    try:
        yield DatabaseUrl(BASE).with_name(name)
    finally:
        execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _has_table(url: DatabaseUrl, table: str) -> bool:
    with psycopg.connect(url.libpq) as connection:
        row = connection.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()
    return row is not None and row[0] is not None


def _process_is_gone(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.1)
    return False


# --- 8: no database ---------------------------------------------------------------------------


def test_without_a_test_database_models_match_skips_naming_the_variable_and_ci_fails(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess("--suite-ci")

    result.assert_outcomes(passed=2, skipped=2)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    lines = report_lines(result)
    assert any(
        line.startswith("FAILED:") and "tests of required kinds" in line for line in lines
    ), lines
    assert any("models_match" in line and "TEST_DATABASE_URL" in line for line in lines), lines


def test_a_kind_the_product_does_not_require_makes_the_skip_a_deviation(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, {"suite_required_kinds": ["database", "integration"]})

    result = without_database.runpytest_subprocess("--suite-ci")

    result.assert_outcomes(passed=2, skipped=2)
    assert result.ret == pytest.ExitCode.OK, "a skip of a kind that is not required does not fail"
    lines = [
        line
        for line in report_lines(result)
        if line.startswith("DEVIATION") and says_may_skip(line)
    ]
    assert len(lines) == 1, report_lines(result)


def test_a_product_that_requires_the_kind_gets_no_such_deviation(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess()

    assert not [line for line in report_lines(result) if says_may_skip(line)]
    assert check_deviations(result) == []


# --- 9: a database of its own -------------------------------------------------------------------


def test_models_match_works_in_a_fresh_database_next_to_the_own_one_and_drops_it(
    with_urls: pytest.Pytester,
) -> None:
    project = make_suite(with_urls, LINEAR, conftest=RECORD_OWN_DATABASE)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.OK
    names = {entry.database for entry in project.upgrades()}
    assert len(names) == 1
    (name,) = names
    assert CHECK_DATABASE.match(name), name
    own, tables = own_database_of(with_urls.path)
    assert name == f"{own}_mig2"
    assert "widgets" not in tables, "the process's own database is not migrated by the check"
    assert "alembic_version" not in tables
    assert name not in databases()
    assert own not in databases()


def test_a_failed_comparison_still_drops_the_database(with_urls: pytest.Pytester) -> None:
    project = make_suite(with_urls, LINEAR, models=MODELS_WITH_COLOR.replace("color", "shade"))

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    (name,) = {entry.database for entry in project.upgrades()}
    assert CHECK_DATABASE.match(name)
    assert name not in databases()


def test_a_failed_upgrade_still_drops_the_database(with_urls: pytest.Pytester) -> None:
    explodes = Rev("exploding", ("0001",), upgrade="op.execute('select 1/0')", file="0002_x.py")
    project = make_suite(with_urls, (CREATE_WIDGETS, explodes))

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    (name,) = {entry.database for entry in project.upgrades()}
    assert name not in databases()


def test_an_interrupted_test_drops_the_database_and_ends_the_runner(
    with_urls: pytest.Pytester,
) -> None:
    sleeps = Rev(
        "sleeping",
        ("0001",),
        upgrade="import time\ntime.sleep(300)",
        file="0002_sleeps.py",
    )
    project = make_suite(
        with_urls,
        (CREATE_WIDGETS, sleeps),
        {"suite_hang_factor": "1", "suite_budgets": "migration=0.5"},
        # A hang takes five seconds rather than half a minute.
        conftest=LOWER_THE_HANG_FLOOR.format(floor=5.0, backstop=20.0),
    )

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    assert "hard limit" in failures(result)
    stuck = [entry for entry in project.upgrades() if entry.revision == "sleeping"]
    assert len(stuck) == 1
    assert stuck[0].database not in databases()
    assert _process_is_gone(stuck[0].pid), "the runner was left running"


def test_a_skipped_test_creates_no_database_and_leaves_none(
    without_database: pytest.Pytester, server: None
) -> None:
    before = databases()
    make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess()

    result.assert_outcomes(passed=2, skipped=2)
    assert not [name for name in databases() - before if name.endswith("_mig2")]


# --- 10: the stale cleanup knows the check's databases ------------------------------------------


def test_a_check_database_left_by_a_killed_run_is_dropped_by_age(
    with_urls: pytest.Pytester,
) -> None:
    old = new_run_id(now=1_000_000_000)
    stale = [
        own_database_name(BASE_NAME, old, "main_mig2"),
        own_database_name(BASE_NAME, old, "gw1_mig2"),
    ]
    kept = [
        own_database_name(BASE_NAME, new_run_id(), "main_mig2"),  # younger than the limit
        own_database_name("another_product", old, "main_mig2"),  # another product's
        own_database_name(BASE_NAME, old, "main_mig3"),  # not a name the package gives
        own_database_name(BASE_NAME, old, "main_mig2") + "_copy",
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


# --- 11: the check does not need the product to migrate the suite's database ------------------


def test_the_check_runs_for_a_product_with_no_migration_command(
    with_urls: pytest.Pytester,
) -> None:
    make_suite(with_urls, LINEAR, {"suite_migrate": "none"})

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    assert any("suite_migrate = none" in line for line in report_lines(result))


# --- 12: the database is found however env.py looks for it ------------------------------------


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_the_migration_environment_finds_the_checks_database_however_it_looks_for_it(
    with_urls: pytest.Pytester, variant: str
) -> None:
    project = make_suite(with_urls, LINEAR, variant=variant)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    upgrades = project.upgrades()
    assert [entry.revision for entry in upgrades] == ["0001", "0002"]
    assert len({entry.database for entry in upgrades}) == 1
    assert CHECK_DATABASE.match(upgrades[0].database)


# --- 13: an env.py that connects elsewhere is stopped before any revision runs ----------------


def test_an_env_that_connects_elsewhere_fails_naming_both_databases_and_changes_nothing(
    with_urls: pytest.Pytester, decoy: DatabaseUrl
) -> None:
    make_suite(with_urls, LINEAR, env=env_source(repr(decoy.raw)))

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    text = failures(result)
    assert decoy.name in text
    assert CHECK_DATABASE_IN_TEXT.search(text), text
    assert not _has_table(decoy, "widgets"), "a revision ran in the database it was not given"


def test_the_comparison_is_guarded_as_the_walk_is(
    with_urls: pytest.Pytester, decoy: DatabaseUrl
) -> None:
    """``env.py`` is right for the walk and elsewhere for the comparison: the second is stopped."""
    prelude = """
        import pathlib

        _calls = pathlib.Path("env_calls.txt")
        _count = int(_calls.read_text()) if _calls.exists() else 0
        _calls.write_text(str(_count + 1))
    """
    env = env_source(f"({decoy.raw!r} if _count else os.environ['DATABASE_URL'])", prelude=prelude)
    project = make_suite(with_urls, (CREATE_WIDGETS,), env=env)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    assert [entry.revision for entry in project.upgrades()] == ["0001"], "the walk was right"
    text = failures(result)
    assert decoy.name in text
    assert CHECK_DATABASE_IN_TEXT.search(text), text


# --- 13a: the runner's environment ------------------------------------------------------------


def test_the_runners_environment_is_the_processs_with_only_the_listed_changes(
    with_urls: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTHER_URL", "postgresql:///another_developer_database")
    monkeypatch.setenv("UNLISTED_URL", "postgresql:///not_a_variable_of_the_suite")
    monkeypatch.setenv("LEGACY_TOKEN", "from-the-developers-shell")
    monkeypatch.setenv("PGOPTIONS", "-c statement_timeout=0")
    settings: dict[str, str | list[str]] = {
        "suite_database_env": ["TEST_DATABASE_URL", "DATABASE_URL", "OTHER_URL"],
        "suite_env_prefixes": "LEGACY_",
        "suite_lock_timeout": "7s",
    }
    project = make_suite(with_urls, LINEAR, settings, conftest=COPY_THE_URL)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    entry = project.upgrades()[0]
    check_url = DatabaseUrl(BASE).with_name(entry.database).raw
    assert CHECK_DATABASE.match(entry.database)
    env = entry.env
    assert env["TEST_DATABASE_URL"] == check_url, "spelled as the source variable is"
    assert env["DATABASE_URL"] == check_url
    assert env["OTHER_URL"] == check_url
    assert env["SUITE_POLICY_MIGRATION_URL"] == check_url
    assert env["UNLISTED_URL"] == "postgresql:///not_a_variable_of_the_suite", "inherited as is"
    assert env["LEGACY_TOKEN"] is None, "the session removed it at its start"
    assert env["LATE_SETTING"] == "late", "the product's conftest set it later"
    own = env["COPIED_URL"] or ""
    assert own.endswith("_main"), "a variable the conftest copied still names the process's own"
    options = " ".join((env["PGOPTIONS"] or "").split())
    assert options.startswith("-c statement_timeout=0")
    assert options.endswith("-c lock_timeout=7s")
    assert entry.lock_timeout == "7s", "the runner's connection carries the lock timeout"
    assert Path(entry.cwd).resolve() == with_urls.path.resolve()


def test_a_variable_the_conftest_copied_from_the_own_url_is_caught_with_advice(
    with_urls: pytest.Pytester,
) -> None:
    project = make_suite(
        with_urls,
        LINEAR,
        env=env_source('os.environ["COPIED_URL"]'),
        conftest=COPY_THE_URL + RECORD_OWN_DATABASE,
    )

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    own, tables = own_database_of(with_urls.path)
    text = failures(result)
    assert "suite_database_env" in text, "it says to list the variable there"
    assert _named_in(text, own)
    assert CHECK_DATABASE_IN_TEXT.search(text)
    assert project.upgrades() == [], "no revision ran"
    assert "widgets" not in tables


# --- 17: a percent-encoded password ------------------------------------------------------------


@pytest.mark.parametrize("variant", ["environment", "ini"])
def test_a_percent_encoded_password_survives_the_runner(
    with_urls: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", with_password(BASE, "p%40ss"))
    project = make_suite(with_urls, LINEAR, variant=variant)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    entry = project.upgrades()[0]
    assert "p%40ss" in (entry.env["TEST_DATABASE_URL"] or ""), "the URL arrived as it was spelled"


# --- 35: several processes ---------------------------------------------------------------------


def test_under_xdist_both_tests_pass_and_no_database_is_left(
    with_urls: pytest.Pytester,
) -> None:
    project = make_suite(with_urls, LINEAR)

    result = with_urls.runpytest_subprocess("-n", "2", *WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.OK
    names = {entry.database for entry in project.upgrades()}
    assert len(names) == 1
    assert CHECK_DATABASE.match(next(iter(names)))
    assert not [name for name in names if name in databases()]


def test_under_xdist_each_configuration_line_is_printed_once(
    with_urls: pytest.Pytester,
) -> None:
    make_suite(
        with_urls,
        LINEAR,
        {"suite_migration_compare": "false", "suite_required_kinds": ["database", "integration"]},
    )

    result = with_urls.runpytest_subprocess("-n", "2", *WITHOUT_STAIRWAY)

    assert result.ret == pytest.ExitCode.OK
    deviations = [line for line in report_lines(result) if line.startswith("DEVIATION")]
    assert len([line for line in deviations if says_not_compared(line)]) == 1, deviations
    assert len([line for line in deviations if says_may_skip(line)]) == 1, deviations


def test_under_xdist_the_line_of_a_check_that_is_off_is_printed_once(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, {"suite_migration_check": None})

    result = without_database.runpytest_subprocess("-n", "2")

    off = [line for line in check_deviations(result) if says_off(line)]
    assert len(off) == 1, report_lines(result)


# --- RunState.base_url -------------------------------------------------------------------------


def test_the_run_state_keeps_the_source_url_as_the_product_gave_it(
    with_urls: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = with_password(BASE.replace("postgresql://", "postgresql+psycopg://", 1), "p%40ss")
    monkeypatch.setenv("TEST_DATABASE_URL", given)
    make_suite(with_urls, LINEAR, {"suite_migration_check": None}, conftest=RECORD_THE_STATE)

    result = with_urls.runpytest_subprocess()

    result.assert_outcomes(passed=1)
    base, own = state_of_run(with_urls.path)
    assert base == given, "not the process's own database, and not respelled"
    assert own is not None
    assert own != given


def test_a_run_without_a_test_database_has_no_source_url(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, {"suite_migration_check": None}, conftest=RECORD_THE_STATE)

    result = without_database.runpytest_subprocess()

    result.assert_outcomes(passed=1)
    assert state_of_run(without_database.path) == (None, None)
