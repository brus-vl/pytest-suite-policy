"""The schema comes from the migrations once per run; tests roll back by default and commit only
where they ask to (README: "The database")."""

from __future__ import annotations

import shlex
import sys

import pytest

pytestmark = pytest.mark.integration

# Stands in for a product's `alembic upgrade head`: a schema and reference data, from the variable
# the package points at the template.
MIGRATE = """
import os
import psycopg
from suite_policy.database import DatabaseUrl

url = DatabaseUrl(os.environ["TEST_DATABASE_URL"])
with psycopg.connect(url.libpq) as connection:
    connection.execute("CREATE TABLE currency (code text PRIMARY KEY)")
    connection.execute("INSERT INTO currency VALUES ('USD'), ('EUR')")
print("migrated", url.name)
"""

COUNT = "SELECT count(*) FROM currency"


def _migrated(suite: pytest.Pytester, command: str | None = None) -> pytest.Pytester:
    suite.makefile(".py", migrate=MIGRATE)
    migrate = command or f"{shlex.quote(sys.executable)} migrate.py"
    suite.makeini(
        f"[pytest]\nstrict = true\nsuite_env_prefixes = none\nsuite_migrate = {migrate}\n"
    )
    return suite


def test_every_process_gets_a_copy_of_the_migrated_template(with_base: pytest.Pytester) -> None:
    _migrated(with_base).makepyfile(
        f"""
        import pytest
        from sqlalchemy import text

        @pytest.mark.database
        @pytest.mark.parametrize("n", range(4))
        def test_sees_the_reference_data(suite_connection, n):
            assert suite_connection.scalar(text("{COUNT}")) == 2
        """
    )
    result = with_base.runpytest_subprocess("-n", "2")
    result.assert_outcomes(passed=4)
    result.stdout.fnmatch_lines(["*schema from the migrations, once*"])


def test_a_commit_inside_a_database_test_is_rolled_back(with_base: pytest.Pytester) -> None:
    _migrated(with_base).makepyfile(
        f"""
        import pytest
        from sqlalchemy import text

        @pytest.mark.database
        def test_writes_and_commits(suite_session):
            suite_session.execute(text("INSERT INTO currency VALUES ('GBP')"))
            suite_session.commit()
            assert suite_session.scalar(text("{COUNT}")) == 3

        @pytest.mark.database
        def test_finds_the_template_state(suite_connection):
            assert suite_connection.scalar(text("{COUNT}")) == 2
        """
    )
    with_base.runpytest_subprocess("-p", "no:randomly").assert_outcomes(passed=2)


def test_an_integration_commit_is_real_and_undone_after_the_test(
    with_base: pytest.Pytester,
) -> None:
    _migrated(with_base).makepyfile(
        f"""
        import pytest
        from sqlalchemy import text

        @pytest.mark.integration
        def test_commits(suite_committed_engine):
            with suite_committed_engine.begin() as connection:
                connection.execute(text("INSERT INTO currency VALUES ('GBP')"))
            with suite_committed_engine.connect() as other:
                assert other.scalar(text("{COUNT}")) == 3

        @pytest.mark.database
        def test_finds_the_template_state(suite_connection):
            assert suite_connection.scalar(text("{COUNT}")) == 2
        """
    )
    with_base.runpytest_subprocess("-p", "no:randomly").assert_outcomes(passed=2)


def test_committing_without_a_template_is_refused(with_base: pytest.Pytester) -> None:
    with_base.makepyfile(
        """
        import pytest

        @pytest.mark.integration
        def test_commits(suite_committed_database_url):
            assert suite_committed_database_url
        """
    )
    result = with_base.runpytest_subprocess()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*needs the migrated template*set suite_migrate*"])


def test_a_failing_migration_refuses_the_run_and_shows_its_output(
    with_base: pytest.Pytester,
) -> None:
    command = f"{shlex.quote(sys.executable)} -c \"print('revision 0042 is broken'); exit(3)\""
    _migrated(with_base, command).makepyfile(
        "import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n"
    )
    result = with_base.runpytest_subprocess()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*exited with 3*", "*revision 0042 is broken*"])


def test_the_package_connections_carry_a_lock_timeout(with_base: pytest.Pytester) -> None:
    _migrated(with_base).makepyfile(
        """
        import pytest
        from sqlalchemy import text

        @pytest.mark.database
        def test_lock_timeout(suite_connection):
            assert suite_connection.scalar(text("SHOW lock_timeout")) == "5s"
        """
    )
    with_base.runpytest_subprocess().assert_outcomes(passed=1)


def test_a_database_without_a_migration_command_refuses_the_run(
    with_base: pytest.Pytester,
) -> None:
    with_base.makeini("[pytest]\nstrict = true\nsuite_env_prefixes = none\n")
    with_base.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
    result = with_base.runpytest_subprocess()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*its schema must come from the product's migrations*"])


def test_a_product_without_migrations_says_so_and_the_report_shows_it(
    with_base: pytest.Pytester,
) -> None:
    with_base.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
    result = with_base.runpytest_subprocess()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*DEVIATION: suite_migrate = none*"])
