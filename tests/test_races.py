"""A race test waits for a session to block on a lock, not for time.

See "The database" in the README.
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
    connection.execute("CREATE TABLE wallet (player int PRIMARY KEY, balance int)")
    connection.execute("INSERT INTO wallet VALUES (1, 100)")
"""


@pytest.fixture
def wallets(with_base: pytest.Pytester) -> pytest.Pytester:
    with_base.makefile(".py", migrate=MIGRATE)
    migrate = f"{shlex.quote(sys.executable)} migrate.py"
    with_base.makeini(
        f"[pytest]\nstrict = true\nsuite_env_prefixes = none\nsuite_migrate = {migrate}\n"
    )
    return with_base


def test_the_contender_is_caught_waiting_on_the_holders_lock(wallets: pytest.Pytester) -> None:
    wallets.makepyfile(
        """
        import threading
        import pytest
        from sqlalchemy import text

        @pytest.mark.integration
        def test_race(suite_committed_engine, suite_until_blocked):
            holder = suite_committed_engine.connect()
            holder.execute(text("SELECT balance FROM wallet WHERE player = 1 FOR UPDATE"))
            done = []

            def contend():
                with suite_committed_engine.begin() as connection:
                    connection.execute(
                        text("UPDATE wallet SET balance = balance - 1 WHERE player = 1")
                    )
                done.append(True)

            contender = threading.Thread(target=contend)
            contender.start()
            suite_until_blocked()
            assert done == []
            holder.commit()
            holder.close()
            contender.join(5)
            assert done == [True]
        """
    )
    wallets.runpytest_subprocess().assert_outcomes(passed=1)


def test_a_race_that_never_happened_fails(wallets: pytest.Pytester) -> None:
    wallets.makepyfile(
        """
        import pytest

        @pytest.mark.integration
        def test_race(suite_committed_engine, suite_until_blocked):
            suite_until_blocked(limit=0.2)
        """
    )
    result = wallets.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*0 sessions waited on a lock after 0.2s*did not happen*"])


def test_a_database_test_may_not_build_a_race(wallets: pytest.Pytester) -> None:
    wallets.makepyfile(
        """
        import pytest

        @pytest.mark.database
        def test_race(suite_until_blocked):
            pass
        """
    )
    result = wallets.runpytest_subprocess()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*suite_until_blocked*"])
