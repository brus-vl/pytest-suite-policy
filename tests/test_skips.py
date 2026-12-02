"""A skipped test of a required kind is "not checked", and in CI that fails the run."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

SKIPPING_SUITE = """
import pytest

@pytest.mark.database
def test_needs_database():
    pytest.skip("no database configured")

@pytest.mark.unit
def test_pure():
    assert True
"""


def test_outside_ci_a_required_skip_is_a_loud_warning(suite: pytest.Pytester) -> None:
    suite.makepyfile(SKIPPING_SUITE)
    result = suite.runpytest()
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["*WARNING: 1 tests of required kinds were skipped*"])


def test_in_ci_a_required_skip_fails_the_run(suite: pytest.Pytester) -> None:
    suite.makepyfile(SKIPPING_SUITE)
    result = suite.runpytest("--suite-ci")
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*FAILED: 1 tests of required kinds*", "*no database configured*"])


def test_the_ci_variable_turns_it_on(
    suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI", "true")
    suite.makepyfile(SKIPPING_SUITE)
    assert suite.runpytest().ret == pytest.ExitCode.TESTS_FAILED


def test_a_skip_marker_counts_too(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.migration
        @pytest.mark.skip(reason="later")
        def test_migration():
            assert True
        """
    )
    assert suite.runpytest("--suite-ci").ret == pytest.ExitCode.TESTS_FAILED


def test_a_skip_in_a_kind_that_is_not_required_does_not_fail(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.unit
        def test_pure():
            pytest.skip("not today")
        """
    )
    assert suite.runpytest("--suite-ci").ret == pytest.ExitCode.OK


def test_an_expected_failure_is_not_a_skip(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.database
        @pytest.mark.xfail(reason="known defect")
        def test_known():
            assert False
        """
    )
    result = suite.runpytest("--suite-ci")
    result.assert_outcomes(xfailed=1)
    assert result.ret == pytest.ExitCode.OK


def test_an_expected_failure_that_passes_fails(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.unit
        @pytest.mark.xfail(reason="was a defect")
        def test_fixed():
            assert True
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(failed=1)


def test_required_skips_are_seen_under_xdist(suite: pytest.Pytester) -> None:
    suite.makepyfile(SKIPPING_SUITE)
    result = suite.runpytest_subprocess("-n", "2", "--suite-ci")
    assert result.ret == pytest.ExitCode.TESTS_FAILED
