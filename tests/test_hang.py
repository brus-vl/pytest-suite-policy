"""A test that hangs fails with its name; the run goes on, or stops with the name in its output."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

# A subprocess suite lowers the floor in its own conftest, so a hang takes half a second.
QUICK = """
import suite_policy.hang as hang

hang.HANG_FLOOR = 0.5
hang.BACKSTOP = 1.0
"""

INI = """
[pytest]
strict = true
suite_env_prefixes = none
suite_migrate = none
suite_hang_factor = 1
"""

HANGS_THEN_PASSES = """
import pytest

@pytest.mark.unit
def test_hangs():
    while True:
        pass

@pytest.mark.unit
def test_after_it():
    assert True
"""


@pytest.fixture
def quick(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    """Inner suites run in this process and share the module: lower the floor, put it back after."""
    import suite_policy.hang as hang

    monkeypatch.setattr(hang, "HANG_FLOOR", 0.5)
    monkeypatch.setattr(hang, "BACKSTOP", 1.0)
    pytester.makeini(INI)
    return pytester


def test_a_hanging_test_fails_with_its_name_and_the_run_goes_on(quick: pytest.Pytester) -> None:
    quick.makepyfile(HANGS_THEN_PASSES)
    result = quick.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        ["*test_hangs*", "*the call of this test ran past its hard limit of 0.5s*"]
    )


def test_a_hang_the_code_caught_still_fails(quick: pytest.Pytester) -> None:
    quick.makepyfile(
        """
        import pytest

        @pytest.mark.unit
        def test_catches_everything():
            try:
                while True:
                    pass
            except Exception:
                pass
        """
    )
    result = quick.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*ran past its hard limit*"])


def test_a_hang_in_a_fixture_fails_the_setup(quick: pytest.Pytester) -> None:
    quick.makepyfile(
        """
        import pytest

        @pytest.fixture
        def never_ready():
            while True:
                pass

        @pytest.mark.unit
        def test_waits(never_ready):
            assert True
        """
    )
    result = quick.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*the setup of this test ran past its hard limit*"])


def test_code_that_keeps_hanging_after_the_interruption_stops_the_run_with_its_name(
    quick: pytest.Pytester,
) -> None:
    quick.makepyfile(
        """
        import pytest

        @pytest.mark.unit
        def test_swallows_and_spins():
            while True:
                try:
                    while True:
                        pass
                except BaseException:
                    pass
        """
    )
    quick.makeconftest(QUICK)  # a process of its own: the floor is lowered there
    result = quick.runpytest_subprocess(timeout=60)
    assert result.ret != pytest.ExitCode.OK
    stderr = result.stderr.str()
    assert "Timeout" in stderr
    assert "test_swallows_and_spins" in stderr


def test_a_slow_test_gets_its_own_limit(quick: pytest.Pytester) -> None:
    quick.makepyfile(
        """
        import time
        import pytest

        @pytest.mark.unit
        @pytest.mark.slow(max_seconds=2, reason="busy on purpose")
        def test_busy_for_a_second():
            start = time.perf_counter()
            while time.perf_counter() - start < 1:
                pass
        """
    )
    result = quick.runpytest()
    result.assert_outcomes(passed=1)


def test_the_factor_cannot_cut_a_test_inside_its_budget(suite: pytest.Pytester) -> None:
    suite.makeini(INI.replace("suite_hang_factor = 1", "suite_hang_factor = 0.5"))
    suite.makepyfile("def test_nothing():\n    pass\n")
    assert suite.runpytest().ret == pytest.ExitCode.USAGE_ERROR


def test_the_report_states_the_limit(suite: pytest.Pytester) -> None:
    suite.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_nothing():\n    pass\n")
    result = suite.runpytest()
    result.stdout.fnmatch_lines(["*hang limit: 10x the budget, at least 30s per phase*"])


def test_pytest_timeout_refuses_the_run(quick: pytest.Pytester) -> None:
    quick.makepyfile(timeout="def pytest_configure(config):\n    pass\n")
    quick.syspathinsert()
    quick.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
    result = quick.runpytest("-p", "timeout")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*pytest-timeout is installed*both use SIGALRM*"])
