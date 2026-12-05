"""The stairway as one of the check's three tests: collected, selected, skipped, set up, guarded.

Criteria 2, 7, 8, 9, 12, 13 and 36 as they apply to ``stairway``: the other two tests are covered
by the files of the first part, and the cases here are the stairway's own — its database is the
process's own with ``_mig1`` after it, and its setup reads the chain, and a forward-only list,
before a missing test database may skip it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from alembic_projects import (
    COPY_THE_URL,
    RECORD_OWN_DATABASE,
    SAFE_LINEAR,
    STAIRWAY,
    STAIRWAY_DATABASE,
    VARIANTS,
    Rev,
    assert_counts,
    assert_failed_at,
    collected,
    env_source,
    failures,
    make_suite,
    own_database_of,
    report_lines,
    run_stairway,
    sql,
    stairway_suite,
    with_password,
)
from postgres_server import BASE, BASE_NAME, databases, execute

from suite_policy.database import DatabaseUrl

pytestmark = pytest.mark.integration

THE_THREE = {"one_head", "stairway", "models_match"}
BROKEN_REVISION = Rev(
    "broken_rev",
    file="0001_broken.py",
    header='raise RuntimeError("this revision cannot be imported")',
)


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


def _names(ids: list[str], config: str = "alembic.ini") -> list[str]:
    return [i.split("::", 1)[1] for i in ids if i.startswith(f"{config}::")]


# --- 2: what a run collects -----------------------------------------------------------------------


@pytest.mark.parametrize("testpaths", ["tests", None], ids=["from testpaths", "from the rootdir"])
def test_a_run_without_arguments_collects_the_three_tests_once_each(
    without_database: pytest.Pytester, testpaths: str | None
) -> None:
    make_suite(without_database, SAFE_LINEAR, {"testpaths": testpaths})

    result = without_database.runpytest_subprocess("--collect-only", "-q")

    ids = collected(result)
    assert sorted(_names(ids)) == sorted(THE_THREE)
    assert ids.count(STAIRWAY) == 1
    assert "tests/test_plain.py::test_plain" in ids


def test_naming_the_configuration_file_collects_the_three_tests_and_nothing_else(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, SAFE_LINEAR)

    result = without_database.runpytest_subprocess("--collect-only", "-q", "alembic.ini")

    ids = collected(result)
    assert set(_names(ids)) == THE_THREE
    assert ids == [i for i in ids if i.startswith("alembic.ini::")]


def test_a_run_that_names_another_path_does_not_collect_the_stairway(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, SAFE_LINEAR, plain_directory="tests/unit")

    named = without_database.runpytest_subprocess("--collect-only", "-q", "tests/unit")
    everything = without_database.runpytest_subprocess("--collect-only", "-q")

    assert collected(named) == ["tests/unit/test_plain.py::test_plain"]
    assert STAIRWAY in collected(everything), "the same project collects it without arguments"


def test_the_stairway_is_of_the_migration_kind_and_the_kind_can_be_deselected(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, SAFE_LINEAR)

    migration = without_database.runpytest_subprocess("--collect-only", "-q", "-m", "migration")
    other = without_database.runpytest_subprocess("--collect-only", "-q", "-m", "not migration")

    assert STAIRWAY in collected(migration)
    assert collected(other) == ["tests/test_plain.py::test_plain"]


def test_the_stairway_is_selected_by_its_name_like_any_test(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, SAFE_LINEAR)

    result = without_database.runpytest_subprocess("--collect-only", "-q", "-k", "stairway")

    assert collected(result) == [STAIRWAY]


def test_a_configuration_in_a_subfolder_is_walked_with_its_script_location_from_the_rootdir(
    with_urls: pytest.Pytester,
) -> None:
    """``alembic -c db/alembic.ini`` run at the rootdir reads ``migrations`` there."""
    project = stairway_suite(
        with_urls,
        SAFE_LINEAR,
        {"suite_alembic_config": "db/alembic.ini", "testpaths": None},
        config="db/alembic.ini",
    )

    listing = with_urls.runpytest_subprocess("--collect-only", "-q")
    assert "db/alembic.ini::stairway" in collected(listing)

    result = with_urls.runpytest_subprocess("db/alembic.ini::stairway")

    result.assert_outcomes(passed=1)
    assert {entry.revision for entry in project.upgrades()} == {"0001", "0002"}


# --- 7: a chain that cannot be read ---------------------------------------------------------------


def test_a_chain_that_cannot_be_read_fails_the_stairway_at_setup_with_alembics_error(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, (BROKEN_REVISION,))

    result = run_stairway(without_database)

    assert_counts(result, failed=1)
    text = failures(result)
    assert_failed_at(text, "setup")
    assert "this revision cannot be imported" in text
    assert "alembic.ini" in text


# --- 8: no test database --------------------------------------------------------------------------


def test_without_a_test_database_the_stairway_skips_naming_the_variable_and_ci_fails(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, SAFE_LINEAR)

    result = run_stairway(without_database, "--suite-ci")

    result.assert_outcomes(skipped=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    lines = report_lines(result)
    assert any("stairway" in line and "TEST_DATABASE_URL" in line for line in lines), lines


def test_a_skipped_stairway_creates_no_database_and_leaves_none(
    without_database: pytest.Pytester, server: None
) -> None:
    before = databases()
    project = make_suite(without_database, SAFE_LINEAR)

    result = run_stairway(without_database)

    result.assert_outcomes(skipped=1)
    assert not [name for name in databases() - before if name.endswith("_mig1")]
    assert project.imports(), "the chain was read before the skip"
    assert project.upgrades() == []


# --- 9: a database of its own ---------------------------------------------------------------------


def test_the_stairway_works_in_a_fresh_database_next_to_the_own_one_and_drops_it(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, SAFE_LINEAR, conftest=RECORD_OWN_DATABASE)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    names = {entry.database for entry in project.upgrades()}
    assert len(names) == 1
    (name,) = names
    assert STAIRWAY_DATABASE.match(name), name
    own, tables = own_database_of(with_urls.path)
    assert name == f"{own}_mig1"
    assert "widgets" not in tables, "the process's own database is not migrated by the check"
    assert name not in databases()


def test_a_failed_stairway_still_drops_its_database(with_urls: pytest.Pytester) -> None:
    broken = Rev(
        "0001",
        upgrade=sql("create table widgets (id integer primary key)"),
        downgrade=sql("drop table widgets"),
        file="0001_widgets.py",
    )
    project = stairway_suite(with_urls, (broken,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    (name,) = {entry.database for entry in project.upgrades()}
    assert STAIRWAY_DATABASE.match(name)
    assert name not in databases()


# --- 12: the database is found however env.py looks for it ----------------------------------------


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_the_stairway_finds_its_database_however_env_looks_for_it(
    with_urls: pytest.Pytester, variant: str
) -> None:
    project = make_suite(with_urls, SAFE_LINEAR, variant=variant)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    names = {entry.database for entry in project.upgrades()}
    assert len(names) == 1
    assert STAIRWAY_DATABASE.match(next(iter(names)))


# --- 13: an env.py that connects elsewhere --------------------------------------------------------


def test_an_env_that_connects_elsewhere_fails_the_stairway_naming_both_databases(
    with_urls: pytest.Pytester, decoy: DatabaseUrl
) -> None:
    project = make_suite(with_urls, SAFE_LINEAR, env=env_source(repr(decoy.raw)))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert decoy.name in text
    assert f"{BASE_NAME}_t" in text
    assert "_mig1" in text, "the check's database"
    assert project.upgrades() == [], "no revision ran"
    assert not _has_table(decoy, "widgets"), "a revision ran in the database it was not given"


def test_a_variable_the_conftest_copied_from_the_own_url_is_caught_with_advice(
    with_urls: pytest.Pytester,
) -> None:
    project = make_suite(
        with_urls,
        SAFE_LINEAR,
        env=env_source('os.environ["COPIED_URL"]'),
        conftest=COPY_THE_URL + RECORD_OWN_DATABASE,
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    own, tables = own_database_of(with_urls.path)
    text = failures(result)
    assert "suite_database_env" in text
    assert own in text
    assert project.upgrades() == []
    assert "widgets" not in tables


# --- 36: the order of the setup -------------------------------------------------------------------


def test_an_unreadable_chain_fails_the_stairway_before_a_missing_database_may_skip_it(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, (BROKEN_REVISION,))

    result = run_stairway(without_database)

    assert_counts(result, failed=1, skipped=0)


def test_a_forward_only_list_that_names_an_unknown_revision_fails_before_a_skip(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, SAFE_LINEAR, {"suite_migration_forward_only": ["no_such_rev"]})

    result = run_stairway(without_database)

    assert_counts(result, failed=1, skipped=0)
    text = failures(result)
    assert_failed_at(text, "setup")
    assert "no_such_rev" in text


def test_a_readable_chain_with_a_valid_list_is_read_and_then_skipped_without_a_database(
    without_database: pytest.Pytester,
) -> None:
    project = make_suite(without_database, SAFE_LINEAR, {"suite_migration_forward_only": ["0001"]})

    result = run_stairway(without_database)

    result.assert_outcomes(skipped=1)
    assert {entry.revision for entry in project.imports()} == {"0001", "0002"}
    assert project.upgrades() == []


# --- noise and passwords --------------------------------------------------------------------------

NOISE = """
import sys

for _index in range({lines}):
    print("stdout noise", _index, "x" * 100)
    sys.stderr.write("stderr noise %d %s\\n" % (_index, "y" * 100))
os.write(1, b"raw descriptor noise\\n" * 4000)
os.write(1, b'{{"ok": true')
"""


def test_an_env_and_revisions_that_log_more_than_64_kb_per_command_neither_break_nor_stall(
    with_urls: pytest.Pytester,
) -> None:
    """Each command of the walk — upgrade, undo, upgrade again — gets the noise."""
    noise = NOISE.format(lines=1500)
    noisy = tuple(
        Rev(
            rev.id,
            rev.down,
            upgrade=noise + rev.upgrade,
            downgrade=noise + rev.downgrade,
            file=rev.file,
            header=noise,
        )
        for rev in SAFE_LINEAR
    )
    stairway_suite(with_urls, noisy, env=env_source(models=False, prelude=noise))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK


@pytest.mark.parametrize("variant", ["environment", "ini"])
def test_a_percent_encoded_password_survives_the_stairways_runner(
    with_urls: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", with_password(BASE, "p%40ss"))
    project = make_suite(with_urls, SAFE_LINEAR, variant=variant)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert "p%40ss" in (project.upgrades()[0].env["TEST_DATABASE_URL"] or "")
