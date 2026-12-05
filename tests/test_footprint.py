"""A command test states its whole footprint; its cost is reported.

See "Reference data and footprints" in the README; the check is a trial.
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
    connection.execute("CREATE TABLE currency (code text PRIMARY KEY)")
    connection.execute("INSERT INTO currency VALUES ('USD'), ('EUR')")
    connection.execute("CREATE TABLE wallet (player int PRIMARY KEY, balance int)")
    connection.execute("INSERT INTO wallet VALUES (1, 100), (2, 100)")
    connection.execute("CREATE TABLE bet (id serial PRIMARY KEY, player int, amount int)")
    connection.execute("CREATE TABLE audit (note text)")
"""

PLACE_BET = """
from sqlalchemy import text

def place_bet(session, player, amount, stray=False):
    values = {"p": player, "a": amount}
    session.execute(text("INSERT INTO bet (player, amount) VALUES (:p, :a)"), values)
    session.execute(text("UPDATE wallet SET balance = balance - :a WHERE player = :p"), values)
    if stray:
        session.execute(text("INSERT INTO audit VALUES ('written by mistake')"))
    session.commit()
"""


@pytest.fixture
def sample_project(with_base: pytest.Pytester) -> pytest.Pytester:
    with_base.makefile(".py", migrate=MIGRATE)
    with_base.makepyfile(bets=PLACE_BET)
    migrate = f"{shlex.quote(sys.executable)} migrate.py"
    with_base.makeini(
        f"[pytest]\nstrict = true\nsuite_env_prefixes = none\nsuite_migrate = {migrate}\n"
    )
    return with_base


def test_the_stated_footprint_passes_and_its_cost_is_reported(
    sample_project: pytest.Pytester,
) -> None:
    sample_project.makepyfile(
        """
        import pytest
        from bets import place_bet

        @pytest.mark.database
        def test_a_bet(suite_session, suite_footprint):
            with suite_footprint(suite_session) as change:
                place_bet(suite_session, player=1, amount=10)
            change.assert_only(gained={"bet": 1}, changed={"wallet"})
        """
    )
    result = sample_project.runpytest_subprocess()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        ["*footprint checks (trial): *s, *% of test time (database *in 1 tests)"]
    )


def test_a_stray_write_into_another_table_fails(sample_project: pytest.Pytester) -> None:
    sample_project.makepyfile(
        """
        import pytest
        from bets import place_bet

        @pytest.mark.database
        def test_a_bet(suite_session, suite_footprint):
            with suite_footprint(suite_session) as change:
                place_bet(suite_session, player=1, amount=10, stray=True)
            change.assert_only(gained={"bet": 1}, changed={"wallet"})
        """
    )
    result = sample_project.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*footprint differs*", "*audit: +1 rows*"])


def test_an_unexpected_change_in_place_fails(sample_project: pytest.Pytester) -> None:
    sample_project.makepyfile(
        """
        import pytest
        from bets import place_bet

        @pytest.mark.database
        def test_a_bet(suite_session, suite_footprint):
            with suite_footprint(suite_session) as change:
                place_bet(suite_session, player=1, amount=10)
            change.assert_only(gained={"bet": 1})
        """
    )
    result = sample_project.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*wallet: rows changed*"])


def test_a_promised_change_that_did_not_happen_fails(sample_project: pytest.Pytester) -> None:
    sample_project.makepyfile(
        """
        import pytest

        @pytest.mark.database
        def test_nothing(suite_session, suite_footprint):
            with suite_footprint(suite_session) as change:
                pass
            change.assert_only(gained={"bet": 1})
        """
    )
    result = sample_project.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*bet: unchanged, expected +1 rows*"])


def test_the_footprint_sees_commits_in_integration(sample_project: pytest.Pytester) -> None:
    sample_project.makepyfile(
        """
        import pytest
        from sqlalchemy.orm import Session
        from bets import place_bet

        @pytest.mark.integration
        def test_a_bet(suite_committed_engine, suite_footprint):
            with suite_committed_engine.connect() as observer:
                with suite_footprint(observer) as change:
                    with Session(suite_committed_engine) as session:
                        place_bet(session, player=2, amount=5)
                    observer.commit()
            change.assert_only(gained={"bet": 1}, changed={"wallet"})
        """
    )
    sample_project.runpytest_subprocess().assert_outcomes(passed=1)


def test_a_refusal_that_wrote_anyway_fails_and_a_clean_one_passes(
    sample_project: pytest.Pytester,
) -> None:
    sample_project.makepyfile(
        """
        import pytest
        from sqlalchemy import text
        from bets import place_bet

        def refuse_but_write(session):
            place_bet(session, player=2, amount=10)
            return "forbidden"

        @pytest.mark.database
        def test_refusal_that_wrote(suite_session, suite_footprint):
            with suite_footprint(suite_session) as change:
                assert refuse_but_write(suite_session) == "forbidden"
            change.assert_nothing_changed()

        @pytest.mark.database
        def test_clean_refusal(suite_session, suite_footprint):
            with suite_footprint(suite_session) as change:
                suite_session.execute(text("SELECT balance FROM wallet WHERE player = 2"))
            change.assert_nothing_changed()
        """
    )
    result = sample_project.runpytest_subprocess()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        ["*the action was to change nothing, and it changed bet: +1 rows, wallet: rows changed*"]
    )
