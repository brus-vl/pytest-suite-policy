"""The suite runs in the same surroundings on every machine.

See "The process around a test" in the README.
"""

from __future__ import annotations

import locale
import os
import time

import pytest

pytestmark = pytest.mark.integration


def _ini(lines: str = "suite_env_prefixes = PRODUCT_") -> str:
    return f"[pytest]\nstrict = true\nsuite_migrate = none\n{lines}\n"


def test_the_products_variables_are_gone_before_its_conftest_is_imported(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRODUCT_API_KEY", "from-the-developers-shell")
    monkeypatch.setenv("PRODUCT_DATABASE_HOST", "their-database")
    monkeypatch.setenv("UNRELATED_SETTING", "kept")
    pytester.makeini(_ini())
    pytester.makeconftest("import os\n\nAT_IMPORT = os.environ.get('PRODUCT_API_KEY')\n")
    pytester.makepyfile(
        """
        import os
        import pytest
        import conftest

        @pytest.mark.unit
        def test_sees_none_of_them():
            assert conftest.AT_IMPORT is None
            assert not [name for name in os.environ if name.startswith("PRODUCT_")]
            assert os.environ["UNRELATED_SETTING"] == "kept"
        """
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*environment: 2 variables starting with PRODUCT_ removed*"])
    assert os.environ["PRODUCT_API_KEY"] == "from-the-developers-shell", "put back after the run"


def test_a_product_must_declare_its_variables(pytester: pytest.Pytester) -> None:
    pytester.makeini("[pytest]\nstrict = true\nsuite_migrate = none\n")
    pytester.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n")
    result = pytester.runpytest()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*suite_env_prefixes is not set*writes `suite_env_prefixes = none`*"]
    )


def test_none_is_a_deviation_in_the_report(pytester: pytest.Pytester) -> None:
    pytester.makeini(_ini("suite_env_prefixes = none"))
    pytester.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n")
    result = pytester.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*DEVIATION: suite_env_prefixes = none*"])


@pytest.mark.parametrize("prefix", ["P", "PATH", "LC_ALL", "SUITE_POLICY_"])
def test_a_prefix_that_would_remove_what_the_process_needs_is_refused(
    pytester: pytest.Pytester, prefix: str
) -> None:
    pytester.makeini(_ini(f"suite_env_prefixes = {prefix}"))
    pytester.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n")
    result = pytester.runpytest()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*suite_env_prefixes: '{prefix}' would remove*"])
    assert "PATH" in os.environ


def test_the_zone_is_far_from_utc_and_the_locale_is_pinned(pytester: pytest.Pytester) -> None:
    pytester.makeini(_ini())
    pytester.makepyfile(
        """
        import locale
        import os
        import subprocess
        import time
        import pytest

        @pytest.mark.unit
        def test_the_process_and_its_children():
            assert time.localtime().tm_gmtoff in (12 * 3600 + 45 * 60, 13 * 3600 + 45 * 60)
            assert os.environ["PGTZ"] == "Pacific/Chatham"
            assert locale.setlocale(locale.LC_ALL) == "C.UTF-8"
            child = subprocess.run(["date", "+%z"], capture_output=True, text=True, check=True)
            assert child.stdout.strip() in ("+1245", "+1345")
        """
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*zone Pacific/Chatham (process and PGTZ), locale C.UTF-8*"])


def test_a_product_can_name_its_own_zone(pytester: pytest.Pytester) -> None:
    pytester.makeini(_ini("suite_env_prefixes = PRODUCT_\nsuite_timezone = UTC"))
    pytester.makepyfile(
        "import time\nimport pytest\n\n@pytest.mark.unit\n"
        "def test_x():\n    assert time.localtime().tm_gmtoff == 0\n"
    )
    pytester.runpytest().assert_outcomes(passed=1)


def test_the_surroundings_come_back_after_the_run(pytester: pytest.Pytester) -> None:
    offset, current = time.localtime().tm_gmtoff, locale.setlocale(locale.LC_ALL)
    pytester.makeini(_ini("suite_env_prefixes = PRODUCT_\nsuite_timezone = America/Caracas"))
    pytester.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n")
    pytester.runpytest().assert_outcomes(passed=1)
    assert time.localtime().tm_gmtoff == offset
    assert locale.setlocale(locale.LC_ALL) == current


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ("suite_timezone = Mars/Olympus", "*suite_timezone: no zone 'Mars/Olympus'*"),
        ("suite_locale = xx_XX.UTF-8", "*suite_locale: this machine has no locale 'xx_XX.UTF-8'*"),
    ],
)
def test_a_zone_or_locale_the_machine_lacks_refuses_the_run(
    pytester: pytest.Pytester, setting: str, message: str
) -> None:
    pytester.makeini(_ini(f"suite_env_prefixes = PRODUCT_\n{setting}"))
    pytester.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n")
    result = pytester.runpytest()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([message])


def test_the_products_reset_hook_runs_after_every_test_even_a_failed_one(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeini(_ini())
    pytester.makeconftest(
        """
        LIMITER = []

        def pytest_suite_reset_state():
            LIMITER.clear()
        """
    )
    pytester.makepyfile(
        """
        import pytest
        import conftest

        @pytest.mark.unit
        def test_fills_the_limiter_and_fails():
            conftest.LIMITER.extend(["call"] * 5)
            assert False

        @pytest.mark.unit
        def test_after_it_finds_the_limiter_empty():
            assert conftest.LIMITER == []
        """
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*state reset after every test by 1 product hooks*"])


def test_the_database_session_runs_in_the_pinned_zone(with_base: pytest.Pytester) -> None:
    with_base.makeini(_ini())
    with_base.makepyfile(
        """
        import pytest
        from sqlalchemy import text

        @pytest.mark.database
        def test_x(suite_connection):
            assert suite_connection.scalar(text("SHOW TimeZone")) == "Pacific/Chatham"
        """
    )
    with_base.runpytest().assert_outcomes(passed=1)
