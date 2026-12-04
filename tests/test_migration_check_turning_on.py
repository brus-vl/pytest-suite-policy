"""Turning the generic migration check on: what a run collects, and what it refuses.

The check is configuration: ``suite_migration_check = alembic`` collects the Alembic configuration
file as a file of tests. A product that does not turn it on is left as it was.

Nothing here needs a database except the run that migrates a chain kept in a subfolder.
"""

from __future__ import annotations

import sys

import pytest
from alembic_projects import (
    ADD_COLOR,
    CREATE_WIDGETS,
    WITHOUT_STAIRWAY,
    check_deviations,
    collected,
    make_suite,
    report_lines,
    says_off,
    write_plain_tests,
)

pytestmark = pytest.mark.integration

LINEAR = (CREATE_WIDGETS, ADD_COLOR)
CHECK_TESTS = {"one_head", "stairway", "models_match"}


def _check_ids(ids: list[str], config: str = "alembic.ini") -> list[str]:
    return [i for i in ids if i.startswith(f"{config}::")]


def _names(ids: list[str], config: str = "alembic.ini") -> list[str]:
    return [i.split("::", 1)[1] for i in _check_ids(ids, config)]


BLOCK_IMPORTS = """
import sys

for name in {names!r}:
    sys.modules[name] = None
import pytest

sys.exit(pytest.main(sys.argv[1:]))
"""


def _run_without(
    suite: pytest.Pytester, *modules: str, args: tuple[str, ...] = ()
) -> pytest.RunResult:
    """Run the inner suite in a process in which ``modules`` cannot be imported or found."""
    script = BLOCK_IMPORTS.format(names=modules)
    return suite.run(sys.executable, "-c", script, *args)


# --- 1: a product that did not turn the check on is left as it was ------------------------------


def test_without_the_setting_the_products_tests_run_as_they_did(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, {"suite_migration_check": None})
    write_plain_tests(without_database.path, names=("test_first", "test_second"))
    (without_database.path / "tests" / "test_broken.py").write_text(
        "import pytest\n\n\n@pytest.mark.unit\ndef test_broken():\n    assert False\n"
    )

    listing = without_database.runpytest_subprocess("--collect-only", "-q")
    assert sorted(collected(listing)) == [
        "tests/test_broken.py::test_broken",
        "tests/test_plain.py::test_first",
        "tests/test_plain.py::test_second",
    ]

    result = without_database.runpytest_subprocess()
    result.assert_outcomes(passed=2, failed=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED


def test_the_only_line_about_a_check_that_is_off_is_a_deviation(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, {"suite_migration_check": None})

    result = without_database.runpytest_subprocess()

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK
    about_the_check = [line for line in report_lines(result) if "migration check" in line.lower()]
    assert len(about_the_check) == 1
    assert about_the_check[0].startswith("DEVIATION")
    assert says_off(about_the_check[0])
    assert check_deviations(result) == about_the_check


def test_without_the_configuration_file_the_report_says_nothing_about_the_check(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, {"suite_migration_check": None}, write_config=False)

    result = without_database.runpytest_subprocess()

    result.assert_outcomes(passed=1)
    assert check_deviations(result) == []
    assert not [line for line in report_lines(result) if "migration check" in line.lower()]


def test_a_product_without_alembic_installed_is_left_alone_while_the_check_is_off(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, {"suite_migration_check": None})

    result = _run_without(without_database, "alembic", "sqlalchemy")

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK


# --- 2: what a run collects --------------------------------------------------------------------


@pytest.mark.parametrize("testpaths", ["tests", None], ids=["from testpaths", "from the rootdir"])
def test_a_run_without_arguments_collects_the_check_once_under_the_configuration_file(
    without_database: pytest.Pytester, testpaths: str | None
) -> None:
    make_suite(without_database, LINEAR, {"testpaths": testpaths})

    result = without_database.runpytest_subprocess("--collect-only", "-q")

    ids = collected(result)
    assert ids.count("alembic.ini::one_head") == 1
    assert ids.count("alembic.ini::models_match") == 1
    assert set(_names(ids)) <= CHECK_TESTS
    assert len(_names(ids)) == len(set(_names(ids))), "each test of the check is collected once"
    assert "tests/test_plain.py::test_plain" in ids


def test_naming_the_configuration_file_collects_only_the_check(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess("--collect-only", "-q", "alembic.ini")

    ids = collected(result)
    assert sorted(set(_names(ids)) & {"one_head", "models_match"}) == ["models_match", "one_head"]
    assert ids == _check_ids(ids), "nothing but the check is collected"
    assert set(_names(ids)) <= CHECK_TESTS


def test_a_run_that_names_another_path_does_not_collect_the_check(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR, plain_directory="tests/unit")

    named = without_database.runpytest_subprocess("--collect-only", "-q", "tests/unit")
    everything = without_database.runpytest_subprocess("--collect-only", "-q")

    assert collected(named) == ["tests/unit/test_plain.py::test_plain"]
    assert _check_ids(collected(everything)), "the same project collects it without arguments"


def test_deselecting_the_migration_kind_deselects_the_check(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess("-m", "not migration")

    result.assert_outcomes(passed=1, deselected=3)
    assert result.ret == pytest.ExitCode.OK


def test_every_test_of_the_check_is_of_the_migration_kind(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess("--collect-only", "-q", "-m", "migration")

    ids = collected(result)
    assert ids == _check_ids(ids)
    assert {"one_head", "models_match"} <= set(_names(ids))


def test_only_the_named_configuration_file_is_collected(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, LINEAR)
    (without_database.path / "other.ini").write_text("[alembic]\nscript_location = migrations\n")

    ids = collected(without_database.runpytest_subprocess("--collect-only", "-q"))

    assert _check_ids(ids, "other.ini") == []


# --- 3: a setting that is not one of the two values --------------------------------------------


@pytest.mark.parametrize("value", ["flyway", "yes"])
def test_a_value_other_than_empty_or_alembic_refuses_the_run_naming_the_setting(
    without_database: pytest.Pytester, value: str
) -> None:
    make_suite(without_database, LINEAR, {"suite_migration_check": value})

    result = without_database.runpytest_subprocess()

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "suite_migration_check" in result.stderr.str()
    assert value in result.stderr.str()


# --- 4: the configuration file -----------------------------------------------------------------


def test_a_configuration_file_that_is_not_there_refuses_the_run_naming_the_path(
    without_database: pytest.Pytester,
) -> None:
    make_suite(
        without_database,
        LINEAR,
        {"suite_alembic_config": "db/missing.ini"},
        write_config=False,
    )

    result = without_database.runpytest_subprocess()

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "db/missing.ini" in result.stderr.str()


def test_a_configuration_in_a_subfolder_resolves_its_script_location_from_the_rootdir(
    with_urls: pytest.Pytester,
) -> None:
    """``alembic -c db/alembic.ini`` run at the rootdir reads ``migrations`` there."""
    make_suite(
        with_urls,
        LINEAR,
        {"suite_alembic_config": "db/alembic.ini", "testpaths": None},
        config="db/alembic.ini",
        script_location="migrations",
    )
    assert not (with_urls.path / "db" / "migrations").exists()

    listing = with_urls.runpytest_subprocess("--collect-only", "-q")
    ids = collected(listing)
    assert {"one_head", "models_match"} <= set(_names(ids, "db/alembic.ini"))
    assert _check_ids(ids, "alembic.ini") == []

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)
    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.OK


# --- 5: the migration kind has to exist --------------------------------------------------------


def test_kinds_without_migration_refuse_a_run_that_turns_the_check_on(
    without_database: pytest.Pytester,
) -> None:
    kinds = ["unit", "database", "integration"]
    make_suite(without_database, LINEAR, {"suite_kinds": kinds})

    result = without_database.runpytest_subprocess()

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "migration" in result.stderr.str()


def test_kinds_without_migration_are_fine_while_the_check_is_off(
    without_database: pytest.Pytester,
) -> None:
    kinds = ["unit", "database", "integration"]
    make_suite(without_database, LINEAR, {"suite_kinds": kinds, "suite_migration_check": None})

    result = without_database.runpytest_subprocess()

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK


# --- 6: the check needs Alembic and SQLAlchemy -------------------------------------------------


@pytest.mark.parametrize("missing", ["alembic", "sqlalchemy"])
def test_a_run_without_alembic_or_sqlalchemy_is_refused_with_the_extra_to_install(
    without_database: pytest.Pytester, missing: str
) -> None:
    make_suite(without_database, LINEAR)

    result = _run_without(without_database, missing)

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "pytest-suite-policy[alembic]" in result.stderr.str()
