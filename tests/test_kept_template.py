"""The migrated template is kept between runs and built again only when the migrations change.

Without ``suite_migration_sources`` the migrations run at the start of every run; with it, a run
whose migrations are those of an earlier run starts from that run's template (README: The database).
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from postgres_server import BASE, BASE_NAME, SERVER, databases, execute

from suite_policy.database import (
    IDENTIFIER_LIMIT,
    KEPT_MARK,
    DatabaseUrl,
    drop_unused_kept_templates,
    kept_template_name,
    sources_fingerprint,
)

# Stands in for `alembic upgrade head`: applies every file of the migrations folder, and leaves a
# line in a log for every time it ran.
MIGRATE = """
import os
import pathlib
import psycopg
from suite_policy.database import DatabaseUrl

url = DatabaseUrl(os.environ["TEST_DATABASE_URL"])
with psycopg.connect(url.libpq) as connection:
    for file in sorted(pathlib.Path("migrations").glob("*.sql")):
        connection.execute(file.read_text())
with open("migrate.log", "a") as log:
    log.write(url.name + "\\n")
"""

SEES_THE_SCHEMA = """
import pytest
from sqlalchemy import text

@pytest.mark.database
def test_sees_the_reference_data(suite_connection):
    assert suite_connection.scalar(text("SELECT count(*) FROM currency")) == 2

@pytest.mark.integration
def test_commits(suite_committed_engine):
    with suite_committed_engine.begin() as connection:
        connection.execute(text("INSERT INTO currency VALUES ('GBP')"))

@pytest.mark.integration
def test_finds_the_migrated_state_again(suite_committed_engine):
    with suite_committed_engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM currency")) == 2
"""

FIRST = (
    "CREATE TABLE currency (code text PRIMARY KEY); INSERT INTO currency VALUES ('USD'), ('EUR');"
)


def _kept() -> set[str]:
    return {name for name in databases() if name.startswith(f"{BASE_NAME}_k")}


@pytest.fixture
def product(with_base: pytest.Pytester) -> Iterator[pytest.Pytester]:
    """A product with one migration, which named what its migrations are made of."""
    with_base.makefile(".py", migrate=MIGRATE)
    with_base.mkdir("migrations").joinpath("0001.sql").write_text(FIRST)
    migrate = f"{shlex.quote(sys.executable)} migrate.py"
    with_base.makeini(
        "[pytest]\nstrict = true\nsuite_env_prefixes = none\n"
        f"suite_migrate = {migrate}\nsuite_migration_sources = migrations\n"
    )
    with_base.makepyfile(SEES_THE_SCHEMA)
    try:
        yield with_base
    finally:
        for name in _kept():
            execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _times_migrated(product: pytest.Pytester) -> int:
    return len((product.path / "migrate.log").read_text().splitlines())


@pytest.mark.unit
def test_the_fingerprint_follows_the_content_the_names_and_the_command(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001.sql").write_text("CREATE TABLE a ()")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "0001.pyc").write_text("compiled")
    first = sources_fingerprint(tmp_path, ("migrations",), "alembic upgrade head")

    (folder / "__pycache__" / "0001.pyc").write_text("compiled again")
    assert sources_fingerprint(tmp_path, ("migrations",), "alembic upgrade head") == first

    assert sources_fingerprint(tmp_path, ("migrations",), "alembic upgrade heads") != first
    (folder / "0001.sql").rename(folder / "0002.sql")
    renamed = sources_fingerprint(tmp_path, ("migrations",), "alembic upgrade head")
    assert renamed != first
    (folder / "0002.sql").write_text("CREATE TABLE a (id int)")
    assert sources_fingerprint(tmp_path, ("migrations",), "alembic upgrade head") != renamed


@pytest.mark.unit
def test_a_source_that_is_not_there_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="neither a file nor a folder"):
        sources_fingerprint(tmp_path, ("migratoins",), "alembic upgrade head")


@pytest.mark.unit
def test_the_kept_name_fits_the_servers_limit() -> None:
    name = kept_template_name("база" * 20, "0123456789abcdef")
    assert len(name.encode()) <= IDENTIFIER_LIMIT
    assert name.endswith("_k0123456789ab_tmpl")


@pytest.mark.integration
def test_a_second_run_with_the_same_migrations_does_not_migrate(product: pytest.Pytester) -> None:
    first = product.runpytest_subprocess("-p", "no:randomly")
    first.assert_outcomes(passed=3)
    first.stdout.fnmatch_lines(["*schema from the migrations, once, via *kept until*"])
    (kept,) = _kept()

    second = product.runpytest_subprocess("-p", "no:randomly")
    second.assert_outcomes(passed=3)
    second.stdout.fnmatch_lines(["*schema from the migrations, kept template reused*"])
    assert _times_migrated(product) == 1
    assert _kept() == {kept}


@pytest.mark.integration
def test_a_changed_migration_builds_the_template_again(product: pytest.Pytester) -> None:
    product.runpytest_subprocess("-p", "no:randomly").assert_outcomes(passed=3)
    (before,) = _kept()

    second = "ALTER TABLE currency ADD COLUMN name text;"
    (product.path / "migrations" / "0002.sql").write_text(second)
    product.makepyfile(
        test_new_column="""
        import pytest
        from sqlalchemy import text

        @pytest.mark.database
        def test_sees_the_new_column(suite_connection):
            assert suite_connection.scalar(text("SELECT count(name) FROM currency")) == 0
        """
    )
    product.runpytest_subprocess("-p", "no:randomly").assert_outcomes(passed=4)
    assert _times_migrated(product) == 2
    assert _kept() - {before}, "the changed migrations got a template of their own"


@pytest.mark.integration
def test_nobody_can_connect_to_a_kept_template(product: pytest.Pytester) -> None:
    product.runpytest_subprocess("-p", "no:randomly").assert_outcomes(passed=3)
    (kept,) = _kept()
    with pytest.raises(psycopg.OperationalError, match="not currently accepting connections"):
        psycopg.connect(SERVER.with_name(kept).libpq)


@pytest.mark.integration
def test_a_failed_migration_keeps_nothing(product: pytest.Pytester) -> None:
    (product.path / "migrations" / "0001.sql").write_text("CREATE TABEL currency ()")
    result = product.runpytest_subprocess()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert _kept() == set()


@pytest.mark.integration
def test_a_fresh_template_can_be_asked_for(product: pytest.Pytester) -> None:
    product.runpytest_subprocess("-p", "no:randomly").assert_outcomes(passed=3)
    result = product.runpytest_subprocess("-p", "no:randomly", "--suite-fresh-template")
    result.assert_outcomes(passed=3)
    assert _times_migrated(product) == 2
    assert len(_kept()) == 1


@pytest.mark.integration
def test_a_source_that_is_not_there_refuses_the_run(product: pytest.Pytester) -> None:
    migrate = f"{shlex.quote(sys.executable)} migrate.py"
    product.makeini(
        "[pytest]\nstrict = true\nsuite_env_prefixes = none\n"
        f"suite_migrate = {migrate}\nsuite_migration_sources = migratoins\n"
    )
    result = product.runpytest_subprocess()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*suite_migration_sources names 'migratoins'*"])


@pytest.mark.integration
def test_kept_templates_of_other_states_go_when_unused_and_nothing_else_does(
    product: pytest.Pytester,
) -> None:
    product.runpytest_subprocess("-p", "no:randomly").assert_outcomes(passed=3)
    (current,) = _kept()
    old = kept_template_name(BASE_NAME, "a" * 12)
    recent = kept_template_name(BASE_NAME, "b" * 12)
    unmarked = kept_template_name(BASE_NAME, "c" * 12)
    for name in (old, recent, unmarked):
        execute(f'CREATE DATABASE "{name}"')
    execute(f"COMMENT ON DATABASE \"{old}\" IS '{KEPT_MARK}1000000000'")
    execute(f"COMMENT ON DATABASE \"{recent}\" IS '{KEPT_MARK}1999999000'")
    try:
        dropped = drop_unused_kept_templates(DatabaseUrl(BASE), current, 6, now=2_000_000_000)
        assert dropped == [old]
        assert {current, recent, unmarked} <= databases()
    finally:
        for name in (old, recent, unmarked):
            execute(f'DROP DATABASE IF EXISTS "{name}"')
