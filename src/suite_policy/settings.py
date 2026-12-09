"""What a product may configure, read once from the pytest configuration into one typed object.

Every setting has a default that matches the rules in the README. A product changes a default in
its ``[tool.pytest.ini_options]``; it cannot switch a rule off by forgetting to configure it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import pytest

from suite_policy.affected import parse_pairs

DEFAULT_KINDS = (
    "unit",
    "application",
    "database",
    "contract",
    "migration",
    "integration",
    "e2e",
)
DEFAULT_ORIGINS = ("acceptance",)
DEFAULT_PURE_KINDS = ("unit", "application")
DEFAULT_NO_DATABASE_KINDS = ("contract",)
DEFAULT_ROLLBACK_KINDS = ("database",)
DEFAULT_REQUIRED_KINDS = ("database", "migration", "integration")
DEFAULT_SLEEP_GUARD_KINDS = ("unit", "application", "contract")
DEFAULT_DATABASE_FIXTURES = (
    "suite_database_url",
    "suite_engine",
    "suite_connection",
    "suite_session",
    "suite_footprint",
    "db_url",
    "db_session",
    "engine",
    "migrated_engine",
)
DEFAULT_APP_FIXTURES = ("app", "client", "settings")
DEFAULT_COMMIT_FIXTURES = (
    "suite_committed_database_url",
    "suite_committed_engine",
    "suite_own_server_url",
    "suite_until_blocked",
)
DEFAULT_BUDGETS = {
    "unit": 0.2,
    "application": 0.5,
    "contract": 1.0,
    "database": 2.0,
    "migration": 5.0,
    "integration": 10.0,
    "e2e": 60.0,
}
DEFAULT_DATABASE_ENV = ("TEST_DATABASE_URL", "DATABASE_URL")
DEFAULT_STALE_HOURS = 6.0
DEFAULT_LOCK_TIMEOUT = "5s"
DEFAULT_HANG_FACTOR = 10.0
DEFAULT_ALEMBIC_CONFIG = "alembic.ini"

BUDGET_FACTOR_ENV = "SUITE_BUDGET_FACTOR"
NO_MIGRATIONS = "none"


def add_ini(parser: pytest.Parser) -> None:
    """Declare every setting, so ``strict_config`` accepts them and ``--help`` lists them."""

    def lines(name: str, help_text: str) -> None:
        parser.addini(name, help_text, "linelist")

    def flag(name: str, help_text: str) -> None:
        parser.addini(name, help_text, "bool", default=True)

    def text(name: str, help_text: str, default: str) -> None:
        parser.addini(name, help_text, "string", default=default)

    lines("suite_kinds", "Kinds of tests; every test carries exactly one")
    lines("suite_origins", "Origin markers (who wrote the test), not kinds")
    lines("suite_pure_kinds", "Kinds that may reach neither the database nor the app")
    lines("suite_no_database_kinds", "Kinds that may reach the app but not the database")
    lines("suite_rollback_kinds", "Kinds that reach the database only in a rolled-back transaction")
    lines("suite_required_kinds", "Kinds whose skip fails a run in CI")
    lines("suite_sleep_guard_kinds", "Kinds in which real waiting fails the test")
    lines("suite_database_fixtures", "Fixture names that reach the database")
    lines("suite_extra_database_fixtures", "Database fixtures added to the defaults")
    lines("suite_app_fixtures", "Fixture names that reach the app")
    lines("suite_extra_app_fixtures", "App fixtures added to the defaults")
    lines("suite_commit_fixtures", "Fixture names that commit for real")
    lines("suite_extra_commit_fixtures", "Committing fixtures added to the defaults")
    lines("suite_budgets", "Per-test time budget per kind, as kind=seconds")
    lines("suite_network_allow_hosts", "Hosts allowed through the network gate")
    lines("suite_database_env", "Variables holding the test database URL; the first is the source")
    lines(
        "suite_migration_sources",
        "Files and folders the migrated schema is made from; with them the migrated template is "
        "kept between runs and rebuilt when they change",
    )
    flag("suite_kind_check", "true: a test without exactly one kind fails; false: report only")
    flag("suite_kind_directories", "A directory named after a kind holds only tests of that kind")
    flag("suite_network_gate", "Refuse outbound connections")
    flag("suite_database_unicode_probe", "Check that the database lower-cases non-Latin letters")
    flag(
        "suite_stack_server",
        "Refuse a database server that does not name this checkout's compose stack",
    )
    text(
        "suite_database_stale_hours",
        "Drop databases this package created more than this many hours ago",
        str(DEFAULT_STALE_HOURS),
    )
    text(
        "suite_migrate",
        "Shell command that migrates the database named by the source variable to head; "
        "required with a test database, `none` for a product without migrations",
        "",
    )
    text(
        "suite_migration_check",
        "The generic migration check: `alembic` turns it on; empty (the default) leaves it off",
        "",
    )
    text(
        "suite_alembic_config",
        "The Alembic configuration file the migration check reads, relative to the rootdir",
        DEFAULT_ALEMBIC_CONFIG,
    )
    flag(
        "suite_migration_compare",
        "The migration check compares the product's models with the migrated schema",
    )
    lines(
        "suite_migration_forward_only",
        "Revisions released before downgrades were required: upgraded with rows, never undone",
    )
    lines(
        "suite_affected_ignore",
        "--suite-affected: patterns of files whose change no test depends on",
    )
    lines(
        "suite_affected_map",
        "--suite-affected: `pattern = path [path ...]`; a changed file that matches counts as a "
        "change to the paths (a folder: every Python file under it)",
    )
    lines(
        "suite_affected_loads",
        "--suite-affected: `file = path [path ...]`; the modules the file loads by a name the "
        "selection cannot read are those under the paths",
    )
    text("suite_lock_timeout", "lock_timeout of the package's connections", DEFAULT_LOCK_TIMEOUT)
    text(
        "suite_hang_factor",
        "A phase of a test is interrupted past its budget times this factor (at least 30 s)",
        str(DEFAULT_HANG_FACTOR),
    )


@dataclass(frozen=True)
class Settings:
    kinds: tuple[str, ...]
    origins: tuple[str, ...]
    pure_kinds: frozenset[str]
    no_database_kinds: frozenset[str]
    rollback_kinds: frozenset[str]
    required_kinds: frozenset[str]
    sleep_guard_kinds: frozenset[str]
    database_fixtures: frozenset[str]
    app_fixtures: frozenset[str]
    commit_fixtures: frozenset[str]
    budgets: dict[str, float]
    budget_factor: float
    kind_check: bool
    kind_directories: bool
    network_gate: bool
    network_allow_hosts: tuple[str, ...]
    database_env: tuple[str, ...]
    database_unicode_probe: bool
    stack_server: bool
    database_stale_hours: float
    migrate: str
    migration_sources: tuple[str, ...]
    lock_timeout: str
    hang_factor: float
    migration_check: str
    alembic_config: str
    migration_compare: bool
    migration_forward_only: tuple[str, ...]
    affected_ignore: tuple[str, ...]
    affected_map: tuple[tuple[str, tuple[str, ...]], ...]
    affected_loads: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def migrate_command(self) -> str:
        """The command to run, or empty when the product declared it has no migrations."""
        return "" if self.migrate == NO_MIGRATIONS else self.migrate


def _lines(config: pytest.Config, name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    value = config.getini(name)
    assert isinstance(value, list)
    return tuple(str(item) for item in value) if value else default


def _fixtures(config: pytest.Config, name: str, default: tuple[str, ...]) -> frozenset[str]:
    base = _lines(config, f"suite_{name}", default)
    return frozenset(base + _lines(config, f"suite_extra_{name}", ()))


def _budgets(config: pytest.Config, kinds: tuple[str, ...]) -> dict[str, float]:
    budgets = {kind: DEFAULT_BUDGETS.get(kind, 1.0) for kind in kinds}
    for line in _lines(config, "suite_budgets", ()):
        kind, separator, seconds = line.partition("=")
        if not separator:
            raise pytest.UsageError(f"suite_budgets: {line!r} is not kind=seconds")
        try:
            budgets[kind.strip()] = float(seconds)
        except ValueError as error:
            raise pytest.UsageError(f"suite_budgets: {seconds!r} is not a number") from error
    return budgets


def _budget_factor() -> float:
    raw = os.environ.get(BUDGET_FACTOR_ENV, "1")
    try:
        factor = float(raw)
    except ValueError as error:
        raise pytest.UsageError(f"{BUDGET_FACTOR_ENV}={raw!r} is not a number") from error
    if factor < 1:
        raise pytest.UsageError(
            f"{BUDGET_FACTOR_ENV}={raw!r}: the factor is for slower machines and cannot tighten "
            "the budgets below their defaults"
        )
    return factor


def _kinds(config: pytest.Config, name: str, default: tuple[str, ...]) -> frozenset[str]:
    return frozenset(_lines(config, name, default))


def _hang_factor(config: pytest.Config) -> float:
    raw = str(config.getini("suite_hang_factor")).strip()
    try:
        factor = float(raw)
    except ValueError as error:
        raise pytest.UsageError(f"suite_hang_factor: {raw!r} is not a number") from error
    if factor < 1:
        raise pytest.UsageError(
            f"suite_hang_factor: {raw!r} would interrupt a test inside its own budget;"
            " it is at least 1"
        )
    return factor


def _pairs(config: pytest.Config, name: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    try:
        return parse_pairs(_lines(config, name, ()), name)
    except ValueError as error:
        raise pytest.UsageError(str(error)) from error


def read(config: pytest.Config) -> Settings:
    kinds = _lines(config, "suite_kinds", DEFAULT_KINDS)
    stale = config.getini("suite_database_stale_hours")
    try:
        stale_hours = float(stale)
    except ValueError as error:
        raise pytest.UsageError(f"suite_database_stale_hours: {stale!r} is not a number") from error
    commit_fixtures = _fixtures(config, "commit_fixtures", DEFAULT_COMMIT_FIXTURES)
    database_fixtures = _fixtures(config, "database_fixtures", DEFAULT_DATABASE_FIXTURES)
    return Settings(
        kinds=kinds,
        origins=_lines(config, "suite_origins", DEFAULT_ORIGINS),
        pure_kinds=_kinds(config, "suite_pure_kinds", DEFAULT_PURE_KINDS),
        no_database_kinds=_kinds(config, "suite_no_database_kinds", DEFAULT_NO_DATABASE_KINDS),
        rollback_kinds=_kinds(config, "suite_rollback_kinds", DEFAULT_ROLLBACK_KINDS),
        required_kinds=_kinds(config, "suite_required_kinds", DEFAULT_REQUIRED_KINDS),
        sleep_guard_kinds=_kinds(config, "suite_sleep_guard_kinds", DEFAULT_SLEEP_GUARD_KINDS),
        # A fixture that commits reaches the database too, whatever list the product kept it in.
        database_fixtures=database_fixtures | commit_fixtures | {"suite_database_url"},
        app_fixtures=_fixtures(config, "app_fixtures", DEFAULT_APP_FIXTURES),
        commit_fixtures=commit_fixtures,
        budgets=_budgets(config, kinds),
        budget_factor=_budget_factor(),
        kind_check=bool(config.getini("suite_kind_check")),
        kind_directories=bool(config.getini("suite_kind_directories")),
        network_gate=bool(config.getini("suite_network_gate")),
        network_allow_hosts=_lines(config, "suite_network_allow_hosts", ()),
        database_env=_lines(config, "suite_database_env", DEFAULT_DATABASE_ENV),
        database_unicode_probe=bool(config.getini("suite_database_unicode_probe")),
        stack_server=bool(config.getini("suite_stack_server")),
        database_stale_hours=stale_hours,
        migrate=str(config.getini("suite_migrate")).strip(),
        migration_sources=_lines(config, "suite_migration_sources", ()),
        lock_timeout=str(config.getini("suite_lock_timeout")).strip() or DEFAULT_LOCK_TIMEOUT,
        hang_factor=_hang_factor(config),
        migration_check=str(config.getini("suite_migration_check")).strip(),
        alembic_config=str(config.getini("suite_alembic_config")).strip() or DEFAULT_ALEMBIC_CONFIG,
        migration_compare=bool(config.getini("suite_migration_compare")),
        migration_forward_only=_lines(config, "suite_migration_forward_only", ()),
        affected_ignore=_lines(config, "suite_affected_ignore", ()),
        affected_map=_pairs(config, "suite_affected_map"),
        affected_loads=_pairs(config, "suite_affected_loads"),
    )
