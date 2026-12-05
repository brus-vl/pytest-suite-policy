"""The noisy run, and reference data unchanged after every test.

See "Reference data and footprints" in the README.
"""

from __future__ import annotations

import shlex
import sys

import pytest

pytestmark = pytest.mark.integration

MIGRATE = """
import os
import psycopg
from suite_policy.database import DatabaseUrl

url = DatabaseUrl(os.environ["TEST_DATABASE_URL"])
with psycopg.connect(url.libpq) as connection:
    connection.execute("CREATE TABLE currency (code text PRIMARY KEY, rate numeric)")
    connection.execute("INSERT INTO currency VALUES ('USD', 1), ('EUR', 0.9)")
    connection.execute("CREATE TABLE bet (id serial PRIMARY KEY, currency text)")
"""

NOISE = """
import psycopg
from suite_policy.database import DatabaseUrl

def pytest_suite_reference_noise(database_url):
    with psycopg.connect(DatabaseUrl(database_url).libpq) as connection:
        connection.execute("INSERT INTO currency VALUES ('XN1', 2), ('XN2', 3)")
"""

COUNTS_THE_WHOLE_TABLE = """
import pytest
from sqlalchemy import text

@pytest.mark.database
def test_two_currencies(suite_connection):
    assert suite_connection.scalar(text("SELECT count(*) FROM currency")) == 2
"""


@pytest.fixture
def sample_project(with_base: pytest.Pytester) -> pytest.Pytester:
    with_base.makefile(".py", migrate=MIGRATE)
    migrate = f"{shlex.quote(sys.executable)} migrate.py"
    with_base.makeini(
        f"[pytest]\nstrict = true\nsuite_env_prefixes = none\nsuite_migrate = {migrate}\n"
    )
    return with_base


def test_a_count_over_the_whole_table_passes_quietly_and_fails_in_the_noisy_run(
    sample_project: pytest.Pytester,
) -> None:
    sample_project.makeconftest(NOISE)
    sample_project.makepyfile(COUNTS_THE_WHOLE_TABLE)
    sample_project.runpytest_subprocess().assert_outcomes(passed=1)
    noisy = sample_project.runpytest_subprocess("--suite-noise")
    noisy.assert_outcomes(failed=1)
    noisy.stdout.fnmatch_lines(["*noisy run: reference data checked after every test*currency*"])


def test_the_noisy_run_needs_the_product_hook(sample_project: pytest.Pytester) -> None:
    sample_project.makepyfile(COUNTS_THE_WHOLE_TABLE)
    result = sample_project.runpytest_subprocess("--suite-noise")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*needs the product's pytest_suite_reference_noise*"])


def test_the_noisy_run_needs_the_template(with_base: pytest.Pytester) -> None:
    with_base.makeconftest(NOISE)
    with_base.makepyfile(COUNTS_THE_WHOLE_TABLE)
    result = with_base.runpytest_subprocess("--suite-noise")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*noisy run adds rows to the migrated template; set suite_migrate*"]
    )


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM currency", "currency: 4 reference rows deleted or rewritten"),
        ("UPDATE currency SET rate = 5 WHERE code = 'USD'", "currency: 1 reference rows*"),
    ],
)
def test_deleting_or_rewriting_reference_rows_fails(
    sample_project: pytest.Pytester, statement: str, message: str
) -> None:
    sample_project.makeconftest(NOISE)
    sample_project.makepyfile(
        f"""
        import pytest
        from sqlalchemy import text

        @pytest.mark.database
        def test_clean_table(suite_connection):
            suite_connection.execute(text("{statement}"))
        """
    )
    result = sample_project.runpytest_subprocess("--suite-noise")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines([f"*changed reference data: {message}*"])


def test_a_test_only_row_under_its_own_key_is_allowed(sample_project: pytest.Pytester) -> None:
    sample_project.makeconftest(NOISE)
    sample_project.makepyfile(
        """
        import pytest
        from sqlalchemy import text

        @pytest.mark.database
        def test_rate_it_needs(suite_connection):
            suite_connection.execute(text("INSERT INTO currency VALUES ('TST', 42)"))
            assert suite_connection.scalar(
                text("SELECT rate FROM currency WHERE code = 'TST'")
            ) == 42
        """
    )
    sample_project.runpytest_subprocess("--suite-noise").assert_outcomes(passed=1)


def test_a_committed_test_is_checked_before_the_database_is_copied_back(
    sample_project: pytest.Pytester,
) -> None:
    sample_project.makeconftest(NOISE)
    sample_project.makepyfile(
        """
        import pytest
        from sqlalchemy import text

        @pytest.mark.integration
        def test_clean_table(suite_committed_engine):
            with suite_committed_engine.begin() as connection:
                connection.execute(text("DELETE FROM currency WHERE code = 'XN1'"))
        """
    )
    result = sample_project.runpytest_subprocess("--suite-noise", "-n", "2")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*currency: 1 reference rows deleted or rewritten*"])
