"""The plugin's own tests: one planted violation per rule, run as an inner suite through pytester.

Every inner suite gets ``strict = true``, which the plugin requires, unless a test is about that
requirement itself.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from postgres_server import BASE, BASE_NAME, SERVER, databases, execute, stack

from suite_policy.database import DatabaseUrl

pytest_plugins = ["pytester"]

# `suite_migrate = none`: most inner suites need no schema; the tests of migrations set their own.
STRICT_INI = """
[pytest]
strict = true
suite_env_prefixes = none
suite_migrate = none
"""


@pytest.fixture
def suite(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    """A pytester with the strictness the plugin requires already configured.

    An inner suite starts outside CI even when the outer run is in CI, so a test of what CI changes
    turns it on itself (``--suite-ci`` or the ``CI`` variable).
    """
    monkeypatch.delenv("CI", raising=False)
    pytester.makeini(STRICT_INI)
    return pytester


# --- A PostgreSQL server, for the tests that need one -----------------------------------------


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    try:
        before = databases()
        named = stack()
    except Exception as error:  # any failure to reach the server is a skip
        pytest.skip(f"no PostgreSQL at {SERVER.redacted}: {error}")
    if not named:
        pytest.skip(
            f"the server at {SERVER.redacted} names no compose stack; run the suite on the "
            "package's own stack: docker compose run --rm tests"
        )
    # The inner suites run in pytester's folders, which no stack is named after.
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", named)
    if BASE_NAME not in before:
        execute(
            f"CREATE DATABASE \"{BASE_NAME}\" TEMPLATE template0 ENCODING 'UTF8' "
            "LC_CTYPE 'en_US.UTF-8' LC_COLLATE 'en_US.UTF-8'"
        )
        before.add(BASE_NAME)
    yield
    leftovers = {name for name in databases() - before if "_t" in name}
    assert not leftovers, f"the run left databases behind: {leftovers}"


@pytest.fixture
def with_base(
    suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, server: None
) -> pytest.Pytester:
    monkeypatch.setenv("TEST_DATABASE_URL", BASE)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return suite


@pytest.fixture
def without_database(suite: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    """An inner suite that is given no test database: neither of the default variables is set."""
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return suite


@pytest.fixture
def with_urls(with_base: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    """A test database named by both variables a product may read: the suite's and its own.

    ``DATABASE_URL`` is what a product's ``env.py`` and settings usually read, so a developer's
    shell holds one (here a database that is not there, which the suite must never touch).
    """
    monkeypatch.setenv("DATABASE_URL", "postgresql:///developer_database")
    return with_base


@pytest.fixture
def scratch(server: None) -> Iterator[DatabaseUrl]:
    """An empty database of the test's own, for the tests that read or fill one directly."""
    name = f"suite_policy_scratch_{uuid.uuid4().hex}"
    execute(f'CREATE DATABASE "{name}"')
    try:
        yield DatabaseUrl(BASE).with_name(name)
    finally:
        execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
