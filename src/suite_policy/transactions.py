"""The two database modes (README: The database), as fixtures.

- **Rolled back** (``database`` tests): ``suite_connection`` opens a transaction that is rolled back
  after the test, and ``suite_session`` is a SQLAlchemy session joined to it with
  ``join_transaction_mode="create_savepoint"``, so a ``commit()`` in the code under test becomes a
  savepoint inside that transaction. Nothing is truncated; the rollback is the cleanup.
- **Committed** (``integration`` tests): ``suite_committed_database_url`` and
  ``suite_committed_engine`` commit for real, and afterwards the process's database is copied
  from the template again, so the next test finds the migrated state. They need ``suite_migrate``:
  without a template there is nothing to return to.

The SQLAlchemy fixtures are synchronous and use psycopg 3 whatever driver the product's URL names;
a product with an async engine builds its own session on ``suite_database_url`` the same way.
Every connection the package opens has ``lock_timeout`` set, so a transaction left open fails the
next test naming the table instead of hanging the run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

from suite_policy import database, reference
from suite_policy.run import settings_of, state_of

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine
    from sqlalchemy.orm import Session


def _sqlalchemy_url(raw: str) -> str:
    """The URL with the psycopg 3 driver: ``postgresql+asyncpg://…`` → ``postgresql+psycopg://…``."""
    scheme, separator, rest = raw.partition("://")
    if not separator:
        raise ValueError(f"{database.DatabaseUrl(raw).redacted} is not a URL")
    return (
        f"postgresql+psycopg://{rest}"
        if scheme.split("+")[0] in {"postgresql", "postgres"}
        else raw
    )


def _engine(url: str, lock_timeout: str) -> Engine:
    try:
        from sqlalchemy import create_engine
    except ImportError:
        pytest.fail(
            "suite-policy: the SQLAlchemy fixtures need SQLAlchemy 2: install "
            "pytest-suite-policy[sqlalchemy]",
            pytrace=False,
        )
    return create_engine(
        _sqlalchemy_url(url),
        connect_args={"options": f"-c lock_timeout={lock_timeout}"},
        pool_pre_ping=True,
    )


@pytest.fixture(scope="session")
def suite_engine(pytestconfig: pytest.Config, suite_database_url: str) -> Iterator[Engine]:
    """An engine on this process's database, for the rolled-back fixtures to open connections on."""
    engine = _engine(suite_database_url, settings_of(pytestconfig).lock_timeout)
    yield engine
    engine.dispose()


@pytest.fixture
def suite_connection(pytestconfig: pytest.Config, suite_engine: Engine) -> Iterator[Connection]:
    """A connection inside a transaction that is rolled back after the test."""
    photo = state_of(pytestconfig).reference_photo
    with suite_engine.connect() as connection:
        transaction = connection.begin()
        problems: list[str] = []
        try:
            yield connection
            if photo is not None and transaction.is_active:
                problems = reference.differences(connection, photo)
        finally:
            if transaction.is_active:
                transaction.rollback()
        if problems:
            pytest.fail(reference.message(problems), pytrace=False)


@pytest.fixture
def suite_session(suite_connection: Connection) -> Iterator[Session]:
    """A session whose ``commit()`` is a savepoint inside the rolled-back transaction."""
    from sqlalchemy.orm import Session

    session = Session(bind=suite_connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def suite_committed_database_url(
    pytestconfig: pytest.Config, suite_database_url: str
) -> Iterator[str]:
    """This process's database for real commits; copied from the template again afterwards."""
    state = state_of(pytestconfig)
    if state.template_url is None or state.database_url is None:
        pytest.fail(
            "suite-policy: a test that commits needs the migrated template to return the database "
            "to; set suite_migrate to the product's migration command",
            pytrace=False,
        )
    problems: list[str] = []
    try:
        yield suite_database_url
        if state.reference_photo is not None:
            import psycopg

            with psycopg.connect(state.database_url.libpq) as connection:
                problems = reference.differences(connection, state.reference_photo)
    finally:
        database.reset_from_template(state.database_url, state.template_url)
    if problems:
        pytest.fail(reference.message(problems), pytrace=False)


@pytest.fixture
def suite_committed_engine(
    pytestconfig: pytest.Config, suite_committed_database_url: str
) -> Iterator[Engine]:
    """An engine whose commits are real; the database returns to the template after the test."""
    engine = _engine(suite_committed_database_url, settings_of(pytestconfig).lock_timeout)
    try:
        yield engine
    finally:
        engine.dispose()
