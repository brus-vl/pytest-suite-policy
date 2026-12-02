"""A server of its own for tests of server-wide state; reruns refused.

See "The database" and "Skips and retries" in the README.
"""

from __future__ import annotations

import shlex
import sys

import pytest

from suite_policy import own_server

pytestmark = pytest.mark.integration

MIGRATE = """
import os
import psycopg
from suite_policy.database import DatabaseUrl

url = DatabaseUrl(os.environ["TEST_DATABASE_URL"])
with psycopg.connect(url.libpq) as connection:
    connection.execute("CREATE TABLE journal (id int)")
"""


def test_a_test_of_server_wide_state_gets_a_migrated_server_nobody_else_uses(
    with_base: pytest.Pytester,
) -> None:
    if own_server._bin_directory() is None:
        pytest.skip(
            "no PostgreSQL server programs here: a server of its own is still started with "
            "initdb, which the stack's tests service does not have"
        )
    with_base.makefile(".py", migrate=MIGRATE)
    migrate = f"{shlex.quote(sys.executable)} migrate.py"
    with_base.makeini(
        f"[pytest]\nstrict = true\nsuite_env_prefixes = none\nsuite_migrate = {migrate}\n"
    )
    with_base.makepyfile(
        """
        import os
        import psycopg
        import pytest
        from suite_policy.database import DatabaseUrl

        @pytest.mark.integration
        def test_snapshots(suite_own_server_url, suite_database_url):
            own = DatabaseUrl(suite_own_server_url)
            with psycopg.connect(own.libpq) as connection:
                assert connection.execute("SELECT count(*) FROM journal").fetchone() == (0,)
                others = connection.execute(
                    "SELECT count(*) FROM pg_database WHERE datname LIKE 'suite_policy_base%%'"
                ).fetchone()
            assert others == (0,), "the shared server's databases are not on this one"
            assert "127.0.0.1" in suite_own_server_url
        """
    )
    with_base.runpytest_subprocess().assert_outcomes(passed=1)


def test_a_database_test_may_not_ask_for_a_server_of_its_own(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.database
        def test_x(suite_own_server_url):
            pass
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*is a database test but reaches suite_own_server_url*"])


def test_a_rerun_plugin_refuses_the_run(suite: pytest.Pytester) -> None:
    suite.makepyfile(rerunfailures="def pytest_configure(config):\n    pass\n")
    suite.syspathinsert()
    suite.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
    result = suite.runpytest("-p", "rerunfailures")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*rerunfailures is installed*passes on the second attempt*"])
