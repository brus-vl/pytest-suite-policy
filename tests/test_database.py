"""Every process of every run gets a PostgreSQL database of its own, and leaves none behind.

These tests need a PostgreSQL server that names a compose stack; the package's own stack gives one
(``docker compose run --rm tests``). A base database with a UTF-8 human locale is created on it
once and kept; the per-process databases are created next to it. Without such a server the tests
skip, which fails the run in CI.
"""

from __future__ import annotations

import pytest
from postgres_server import BASE_NAME, SERVER, databases, execute

from suite_policy.database import new_run_id, own_database_name

pytestmark = pytest.mark.integration

RECORDS_ITS_DATABASE = """
import os
import pathlib
import psycopg
import pytest
from suite_policy.database import DatabaseUrl

@pytest.mark.database
@pytest.mark.parametrize("n", range({count}))
def test_writes(suite_database_url, n):
    assert os.environ["TEST_DATABASE_URL"] == suite_database_url
    url = DatabaseUrl(suite_database_url)
    with psycopg.connect(url.libpq) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS t (n int)")
        conn.execute("INSERT INTO t VALUES (%s)", (n,))
    pathlib.Path("{out}", url.name).write_text("")
"""


def test_a_run_creates_its_own_database_and_drops_it(with_base: pytest.Pytester) -> None:
    out = with_base.mkdir("seen")
    with_base.makepyfile(RECORDS_ITS_DATABASE.format(count=1, out=out))
    result = with_base.runpytest_subprocess()
    result.assert_outcomes(passed=1)
    (name,) = [path.name for path in out.iterdir()]
    assert name.startswith(f"{BASE_NAME}_t")
    assert name.endswith("_main")
    assert name not in databases()


def test_every_worker_gets_a_different_database(with_base: pytest.Pytester) -> None:
    out = with_base.mkdir("seen")
    with_base.makepyfile(RECORDS_ITS_DATABASE.format(count=8, out=out))
    result = with_base.runpytest_subprocess("-n", "2")
    result.assert_outcomes(passed=8)
    names = {path.name for path in out.iterdir()}
    assert len(names) == 2
    assert {name.rsplit("_", 1)[1] for name in names} == {"gw0", "gw1"}
    assert len({name.rsplit("_", 1)[0] for name in names}) == 1, "one run id for all workers"


def test_database_url_is_redirected_when_it_is_set(
    with_base: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql:///the_development_database")
    with_base.makepyfile(
        """
        import os
        import pytest

        @pytest.mark.database
        def test_redirected(suite_database_url):
            assert os.environ["DATABASE_URL"] == suite_database_url
        """
    )
    with_base.runpytest_subprocess().assert_outcomes(passed=1)


def test_stale_databases_of_this_base_are_dropped_and_nothing_else(
    with_base: pytest.Pytester,
) -> None:
    stale = own_database_name(BASE_NAME, new_run_id(now=1_000_000_000), "main")
    unrelated = f"{BASE_NAME}_keep_me"
    execute(f'CREATE DATABASE "{stale}"')
    execute(f'CREATE DATABASE "{unrelated}"')
    try:
        with_base.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
        result = with_base.runpytest_subprocess()
        result.stdout.fnmatch_lines(["*dropped 1 stale test databases*"])
        present = databases()
        assert stale not in present
        assert unrelated in present
    finally:
        execute(f'DROP DATABASE IF EXISTS "{stale}"')
        execute(f'DROP DATABASE IF EXISTS "{unrelated}"')


def test_a_database_that_cannot_lower_case_non_latin_letters_is_refused(
    suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, server: None
) -> None:
    base = "suite_policy_c_locale"
    execute(f'DROP DATABASE IF EXISTS "{base}"')
    execute(
        f"CREATE DATABASE \"{base}\" TEMPLATE template0 ENCODING 'UTF8' LC_CTYPE 'C' LC_COLLATE 'C'"
    )
    try:
        monkeypatch.setenv("TEST_DATABASE_URL", SERVER.with_name(base).raw)
        suite.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
        result = suite.runpytest_subprocess()
        assert result.ret == pytest.ExitCode.USAGE_ERROR
        result.stderr.fnmatch_lines(["*Case-insensitive unique indexes would then pass tests*"])
    finally:
        execute(f'DROP DATABASE IF EXISTS "{base}" WITH (FORCE)')


def test_without_a_database_the_fixture_skips_and_ci_fails(
    suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.database
        def test_store(suite_database_url):
            assert suite_database_url
        """
    )
    result = suite.runpytest("--suite-ci")
    result.assert_outcomes(skipped=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["*no test database: set TEST_DATABASE_URL*"])


def test_an_unreachable_server_is_a_clear_error_before_any_test(
    suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:9/shop_test")
    suite.makepyfile("import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n")
    result = suite.runpytest_subprocess()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*cannot prepare a test database from TEST_DATABASE_URL*"])
    assert "INTERNALERROR" not in result.stderr.str() + result.stdout.str()
