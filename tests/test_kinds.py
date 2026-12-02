"""Every test is of exactly one kind, and its kind decides what it may touch.

See "Kinds of tests" in the README.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

FIXTURES = """
import pytest

@pytest.fixture
def db_session():
    return object()

@pytest.fixture
def ledger(db_session):
    return db_session

@pytest.fixture
def client():
    return object()

@pytest.fixture
def suite_committed_engine():
    return object()
"""


def _test_using(kind: str, fixture: str) -> str:
    return f"""
import pytest

@pytest.mark.{kind}
def test_it({fixture}):
    assert {fixture}
"""


def test_a_test_without_a_kind_fails(suite: pytest.Pytester) -> None:
    suite.makepyfile("def test_unmarked():\n    assert True\n")
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*needs exactly one kind marker*found none*"])


def test_a_test_with_two_kinds_fails(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.unit
        @pytest.mark.database
        def test_both():
            assert True
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*found unit, database*"])


def test_a_kind_set_on_the_module_counts(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        pytestmark = pytest.mark.unit

        def test_inherits():
            assert True
        """
    )
    suite.runpytest().assert_outcomes(passed=1)


def test_the_origin_marker_sits_next_to_the_kind(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.acceptance
        @pytest.mark.application
        def test_oracle():
            assert True
        """
    )
    suite.runpytest().assert_outcomes(passed=1)


@pytest.mark.parametrize(
    ("kind", "fixture", "reached"),
    [
        ("unit", "ledger", "db_session"),
        ("unit", "client", "client"),
        ("application", "db_session", "db_session"),
        ("application", "client", "client"),
        ("contract", "ledger", "db_session"),
        ("database", "suite_committed_engine", "suite_committed_engine"),
    ],
)
def test_a_kind_reaching_what_it_may_not_fails(
    suite: pytest.Pytester, kind: str, fixture: str, reached: str
) -> None:
    suite.makeconftest(FIXTURES)
    suite.makepyfile(_test_using(kind, fixture))
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([f"*is a {kind} test but reaches {reached}*"])


@pytest.mark.parametrize(
    ("kind", "fixture"),
    [
        ("contract", "client"),
        ("database", "db_session"),
        ("migration", "suite_committed_engine"),
        ("integration", "suite_committed_engine"),
        ("integration", "client"),
        ("e2e", "client"),
    ],
)
def test_a_kind_may_reach_what_it_owns(suite: pytest.Pytester, kind: str, fixture: str) -> None:
    suite.makeconftest(FIXTURES)
    suite.makepyfile(_test_using(kind, fixture))
    suite.runpytest().assert_outcomes(passed=1)


def test_a_product_can_name_its_own_database_fixtures(suite: pytest.Pytester) -> None:
    suite.makeini(
        """
        [pytest]
        strict = true
        suite_env_prefixes = none
        suite_extra_database_fixtures = ledger_store
        """
    )
    suite.makeconftest(
        """
        import pytest

        @pytest.fixture
        def ledger_store():
            return {"ledger": 1}
        """
    )
    suite.makepyfile(_test_using("application", "ledger_store"))
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*is a application test but reaches ledger_store*"])


MISPLACED = "import pytest\n\n@pytest.mark.database\ndef test_x():\n    assert True\n"


def test_a_directory_named_after_a_kind_holds_only_that_kind(suite: pytest.Pytester) -> None:
    suite.mkpydir("tests")
    unit = suite.mkpydir("tests/unit")
    (unit / "test_misplaced.py").write_text(MISPLACED)
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*is marked database but sits under unit/*"])


def test_the_outermost_kind_directory_decides(suite: pytest.Pytester) -> None:
    suite.mkpydir("tests")
    suite.mkpydir("tests/integration")
    nested = suite.mkpydir("tests/integration/database")
    (nested / "test_orders.py").write_text(
        "import pytest\n\n@pytest.mark.integration\ndef test_x():\n    assert True\n"
    )
    suite.runpytest().assert_outcomes(passed=1)


def test_the_directory_check_can_be_switched_off(suite: pytest.Pytester) -> None:
    suite.makeini(
        """
        [pytest]
        strict = true
        suite_env_prefixes = none
        suite_kind_directories = false
        """
    )
    unit = suite.mkpydir("unit")
    (unit / "test_misplaced.py").write_text(MISPLACED)
    suite.runpytest().assert_outcomes(passed=1)


def test_an_unknown_marker_is_an_error(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.unti
        def test_typo():
            assert True
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*'unti' not found in `markers`*"])


def test_the_plugin_refuses_a_configuration_without_strictness(pytester: pytest.Pytester) -> None:
    pytester.makeini("[pytest]\nsuite_env_prefixes = none\n")
    pytester.makepyfile("def test_x():\n    assert True\n")
    result = pytester.runpytest()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*strict_markers, strict_xfail must be on*"])


def test_slow_without_a_reason_fails(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.unit
        @pytest.mark.slow(max_seconds=3)
        def test_slow():
            assert True
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*slow without max_seconds=<number> and reason=<text>*"])


def test_the_kind_check_can_be_report_only_while_a_suite_is_adopted(
    suite: pytest.Pytester,
) -> None:
    suite.makeini(
        """
        [pytest]
        strict = true
        suite_env_prefixes = none
        suite_kind_check = false
        """
    )
    suite.makepyfile("def test_unmarked():\n    assert True\n")
    result = suite.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*kind check OFF (report only)*", "*1 tests have no single kind*"])


def test_a_product_can_rename_its_kinds(suite: pytest.Pytester) -> None:
    suite.makeini(
        """
        [pytest]
        strict = true
        suite_env_prefixes = none
        suite_kinds =
            fast
            persistence
        """
    )
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.fast
        def test_fast():
            assert True
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["fast *1*"])


def test_kinds_are_checked_under_xdist(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        def test_unmarked():
            assert True

        @pytest.mark.unit
        def test_marked():
            assert True
        """
    )
    result = suite.runpytest_subprocess("-n", "2")
    result.assert_outcomes(passed=1, errors=1)
