"""Real waiting fails unit, application and contract tests.

See "The process around a test" in the README.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("kind", ["unit", "application", "contract"])
def test_time_sleep_fails_a_kind_that_must_move_a_clock(suite: pytest.Pytester, kind: str) -> None:
    suite.makepyfile(
        f"""
        import time
        import pytest

        @pytest.mark.{kind}
        def test_retries():
            time.sleep(0.01)
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([f"*time.sleep(0.01) in a {kind} test*inject the*"])


def test_asyncio_sleep_fails_too_and_a_zero_pause_does_not(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import asyncio
        import pytest

        @pytest.mark.application
        def test_yields():
            asyncio.run(asyncio.sleep(0))

        @pytest.mark.application
        def test_backs_off():
            asyncio.run(asyncio.sleep(0.5))
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*asyncio.sleep(0.5) in a application test*"])


def test_a_swallowed_refusal_still_fails_the_test(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import time
        import pytest

        def retry_quietly():
            try:
                time.sleep(1)
            except Exception:
                return "gave up"

        @pytest.mark.unit
        def test_swallows():
            assert retry_quietly() == "gave up"
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*time.sleep(1) in a unit test*"])


def test_a_fixture_that_sleeps_fails_the_test_at_setup(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import time
        import pytest

        @pytest.fixture
        def warmed_up():
            time.sleep(0.01)

        @pytest.mark.unit
        def test_x(warmed_up):
            pass
        """
    )
    suite.runpytest().assert_outcomes(errors=1)


def test_integration_may_wait_and_the_real_sleep_is_back_after_a_guarded_test(
    suite: pytest.Pytester,
) -> None:
    suite.makepyfile(
        """
        import time
        import pytest

        @pytest.mark.unit
        def test_first():
            pass

        @pytest.mark.integration
        def test_waits_for_a_real_queue():
            time.sleep(0.01)
        """
    )
    suite.runpytest("-p", "no:randomly").assert_outcomes(passed=2)
