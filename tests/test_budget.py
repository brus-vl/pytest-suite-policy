"""Every kind has a per-test time budget; a test over it fails the run unless marked slow."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

# Busy for 0.3 s rather than asleep: real waiting in a unit test is refused on its own.
BUSY_UNIT_TEST = """
import time
import pytest

@pytest.mark.unit
{extra}
def test_busy():
    start = time.perf_counter()
    while time.perf_counter() - start < 0.3:
        pass
"""


def test_a_test_over_its_kind_budget_fails_the_run(suite: pytest.Pytester) -> None:
    suite.makepyfile(BUSY_UNIT_TEST.format(extra=""))
    result = suite.runpytest()
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*FAILED: 1 tests over their kind budget*", "*budget 0.20s*"])


def test_slow_with_a_reason_raises_the_budget(suite: pytest.Pytester) -> None:
    extra = '@pytest.mark.slow(max_seconds=2, reason="busy on purpose")'
    suite.makepyfile(BUSY_UNIT_TEST.format(extra=extra))
    result = suite.runpytest()
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK


def test_a_slower_machine_multiplies_the_budgets(
    suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUITE_BUDGET_FACTOR", "5")
    suite.makepyfile(BUSY_UNIT_TEST.format(extra=""))
    result = suite.runpytest()
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["*budget factor 5*"])


def test_the_factor_cannot_tighten_the_policy(
    suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUITE_BUDGET_FACTOR", "0.5")
    suite.makepyfile(BUSY_UNIT_TEST.format(extra=""))
    result = suite.runpytest()
    assert result.ret == pytest.ExitCode.USAGE_ERROR


def test_a_product_can_set_its_own_budget(suite: pytest.Pytester) -> None:
    suite.makeini(
        """
        [pytest]
        strict = true
        suite_env_prefixes = none
        suite_budgets = unit=1
        """
    )
    suite.makepyfile(BUSY_UNIT_TEST.format(extra=""))
    assert suite.runpytest().ret == pytest.ExitCode.OK


def test_the_budget_holds_under_xdist(suite: pytest.Pytester) -> None:
    suite.makepyfile(BUSY_UNIT_TEST.format(extra=""))
    result = suite.runpytest_subprocess("-n", "2")
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*FAILED: 1 tests over their kind budget*"])


def test_the_report_lists_every_kind(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.unit
        def test_one():
            assert True

        @pytest.mark.application
        def test_two():
            assert True
        """
    )
    result = suite.runpytest()
    result.stdout.fnmatch_lines(["*suite policy*", "unit *1*", "application *1*"])
