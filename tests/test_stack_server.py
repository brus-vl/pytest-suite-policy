"""Tests run only on the compose stack of their own checkout.

See "The checkout's own stack" in the README.

A server installed on the machine keeps what runs leave on it; a server two checkouts share lets
them get in each other's way. The stack's server names its compose project in ``cluster_name``,
and a run refuses a server that names none or another before it creates or drops anything.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from postgres_server import BASE, BASE_NAME, databases, execute

from suite_policy.database import (
    ForeignServer,
    compose_project_name,
    expected_stack,
    new_run_id,
    own_database_name,
    require_stack,
)

ONE_TEST = "import pytest\n\n@pytest.mark.unit\ndef test_x():\n    assert True\n"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("folder", "project"),
    [
        ("modus-run", "modus-run"),
        ("Family Budget", "familybudget"),
        ("_lint.configs-5266ea", "lintconfigs-5266ea"),
        ("--draft", "draft"),
    ],
)
def test_a_folder_is_named_as_compose_names_its_project(folder: str, project: str) -> None:
    assert compose_project_name(folder) == project


@pytest.mark.unit
def test_the_stack_is_the_compose_project_and_else_the_folder() -> None:
    root = Path("/work/Family Budget")
    assert expected_stack({"COMPOSE_PROJECT_NAME": "budget-a"}, root) == "budget-a"
    assert expected_stack({"COMPOSE_PROJECT_NAME": "  "}, root) == "familybudget"
    assert expected_stack({}, root) == "familybudget"


@pytest.mark.unit
def test_a_server_that_names_no_stack_is_refused() -> None:
    with pytest.raises(ForeignServer, match="names no compose stack"):
        require_stack("", "budget-a", "postgresql://localhost/postgres")


@pytest.mark.unit
def test_a_server_of_another_stack_is_refused_by_both_names() -> None:
    with pytest.raises(ForeignServer, match=r"'budget-b'.*'budget-a'"):
        require_stack("budget-b", "budget-a", "postgresql://postgres/postgres")


@pytest.mark.unit
def test_the_checkouts_own_stack_passes() -> None:
    require_stack("budget-a", "budget-a", "postgresql://postgres/postgres")


@pytest.mark.integration
def test_a_run_on_its_own_stack_says_so(with_base: pytest.Pytester) -> None:
    with_base.makepyfile(ONE_TEST)
    result = with_base.runpytest_subprocess()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*database server is this checkout's stack, *"])


@pytest.mark.integration
def test_another_checkouts_server_is_refused_and_left_untouched(
    with_base: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = own_database_name(BASE_NAME, new_run_id(now=1_000_000_000), "main")
    execute(f'CREATE DATABASE "{stale}"')
    try:
        before = databases()
        monkeypatch.setenv("COMPOSE_PROJECT_NAME", "another-checkout")
        with_base.makepyfile(ONE_TEST)
        result = with_base.runpytest_subprocess()
        assert result.ret == pytest.ExitCode.USAGE_ERROR
        result.stderr.fnmatch_lines(["*names itself *this checkout's stack is 'another-checkout'*"])
        assert databases() == before, "a refused server had databases created or dropped"
    finally:
        execute(f'DROP DATABASE IF EXISTS "{stale}"')


@pytest.mark.integration
def test_a_client_cannot_name_the_stack_itself(
    with_base: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "another-checkout")
    forged = f"{BASE}?options=-c%20cluster_name%3Danother-checkout"
    monkeypatch.setenv("TEST_DATABASE_URL", forged)
    with_base.makepyfile(ONE_TEST)
    result = with_base.runpytest_subprocess()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*cannot prepare a test database from TEST_DATABASE_URL*"])


@pytest.mark.integration
def test_switching_the_check_off_is_a_stated_deviation(
    with_base: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "another-checkout")
    with_base.makeini(
        "[pytest]\nstrict = true\nsuite_env_prefixes = none\nsuite_migrate = none\n"
        "suite_stack_server = false\n"
    )
    with_base.makepyfile(ONE_TEST)
    result = with_base.runpytest_subprocess()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*DEVIATION: suite_stack_server = false*"])
