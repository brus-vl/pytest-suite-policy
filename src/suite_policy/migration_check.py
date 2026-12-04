"""The generic migration check: the product's Alembic chain, run the way production runs it.

See "The migration check" in the README.

With ``suite_migration_check = alembic`` the Alembic configuration file (``suite_alembic_config``,
``alembic.ini`` by default) is collected as a test file holding tests of the ``migration`` kind:

- ``one_head``: the chain has exactly one head;
- ``models_match``: with every revision applied in a fresh database, Alembic's comparison of the
  product's target metadata with the database finds nothing (what ``alembic check`` does).

A run without arguments (from ``testpaths``, or from the rootdir when there are none) collects the
file next to the suite's own tests — each process decides it for itself, xdist workers included;
``pytest alembic.ini`` runs the check alone, and a run that names other paths does not collect it.
The chain is read in the runner process when a test starts, so nothing of the product is imported
here; the budget of ``models_match`` is the ``migration`` budget times the number of revisions. It
works in a fresh database of its own, created next to the source database and dropped afterwards,
never in the process's copy of the migrated template.

A failure names the step — ``setup``, ``upgrade`` or ``comparison`` — with the error Alembic or the
database gave, and the revision and its file for a failed upgrade, or the configuration file for a
failure of no revision; it is rendered without a traceback of the package.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar, NoReturn

import pytest

from suite_policy import database, hang
from suite_policy.alembic_chain import Chain, ChainUnreadable
from suite_policy.alembic_runner import AlembicProcess, Reply, RunnerGone
from suite_policy.run import LIMIT, SETTINGS, settings_of, state_of
from suite_policy.settings import Settings

DEVIATION_PROPERTY = "suite_migration_deviation"
"""A ``user_property`` whose value is the list of a test's deviation lines."""
SUMMARY_PROPERTY = "suite_migration_summary"
"""A ``user_property`` whose value is the list of a test's summary lines."""
STEPS = ("setup", "upgrade", "rows", "downgrade", "re-upgrade", "comparison")
ALEMBIC = "alembic"
KIND = "migration"
EXTRA = "pytest-suite-policy[alembic]"
_DATABASE_SUFFIX = "mig2"
# one_head's runner gets the database variables pointed at a database that is never created, so
# product code that reads them at import can be imported, and any connection fails.
_NO_DATABASE_SUFFIX = "mig0"


class MigrationFailure(Exception):
    """One step of the check failed; rendered by the items' ``repr_failure`` without a traceback.

    ``revision`` and ``path`` are empty for a failure that belongs to no revision (``setup`` before
    the chain is read, ``one_head``, ``comparison``); an ``upgrade`` failure names the revision
    whose step failed.
    """

    def __init__(
        self, step: str, detail: str, revision: str = "", path: Path | None = None
    ) -> None:
        super().__init__(f"{revision} {step}: {detail}".strip())
        self.step = step
        self.detail = detail
        self.revision = revision
        self.path = path


def _on(settings: Settings) -> bool:
    return settings.migration_check == ALEMBIC


def _config_path(config: pytest.Config, settings: Settings) -> Path:
    return config.rootpath / settings.alembic_config


class MigrationChainFile(pytest.File):
    """The Alembic configuration file, collected as the check's tests."""

    def collect(self) -> Iterator[pytest.Item]:
        settings = settings_of(self.config)
        tests: list[_CheckItem] = [OneHead.from_parent(self, name="one_head")]
        if settings.migration_compare:
            tests.append(ModelsMatch.from_parent(self, name="models_match"))
        for test in tests:
            test.add_marker(KIND)
            yield test


class _CheckItem(pytest.Item):
    """A test of the check: a runner from setup to teardown, and a database of its own if needed."""

    uses_database: ClassVar[bool] = False
    _runner: AlembicProcess | None = None
    _database: database.DatabaseUrl | None = None
    _chain: Chain = Chain(revisions=(), heads=())

    @property
    def shown_config(self) -> str:
        try:
            return self.path.relative_to(self.config.rootpath).as_posix()
        except ValueError:
            return str(self.path)

    def shown_path(self, path: Path | None) -> str:
        if path is None:
            return ""
        try:
            return path.relative_to(self.config.rootpath).as_posix()
        except ValueError:
            return str(path)

    def fail(self, failure: MigrationFailure) -> NoReturn:
        if failure.revision:
            place = f"revision {failure.revision}"
            if failure.path is not None:
                place += f" ({self.shown_path(failure.path)})"
        else:
            place = self.shown_config
            if failure.step == "comparison" and self._chain.heads:
                place += f", heads {', '.join(self._chain.heads)}"
        pytest.fail(f"step {failure.step}, {place}:\n{failure.detail}", pytrace=False)

    def setup(self) -> None:
        try:
            self._set_up()
        except hang.TestHung:
            # The hang guard fails the phase with its own message once it returns.
            return

    def _set_up(self) -> None:
        config = self.config
        settings = settings_of(config)
        state = state_of(config)
        worker = str(getattr(config, "workerinput", {}).get("workerid", "main"))
        suffix = _DATABASE_SUFFIX if self.uses_database else _NO_DATABASE_SUFFIX
        process = f"{worker}_{suffix}"
        base = state.base_url
        runner_url = None
        if base is not None:
            runner_url = base.with_name(database.own_database_name(base.name, state.run, process))
        self._runner = AlembicProcess(
            self.path, config.rootpath, runner_url, settings.database_env, settings.lock_timeout
        )
        failure: MigrationFailure | None = None
        try:
            self._chain = self._runner.chain()
        except (ChainUnreadable, RunnerGone) as error:
            failure = MigrationFailure("setup", f"the chain cannot be read: {error}")
        if failure is not None:
            self.fail(failure)
        if not self.uses_database:
            return
        if base is None:
            pytest.skip(f"no test database: set {state.database_source or 'suite_database_env'}")
        try:
            self._database = database.create_own_database(base, state.run, process)
        except Exception as error:
            failure = MigrationFailure("setup", f"cannot create the check's database: {error}")
        if failure is not None:
            self.fail(failure)
        self._limit(settings, state.run, len(self._chain.revisions))

    def _limit(self, settings: Settings, run: str, revisions: int) -> None:
        budget = settings.budgets.get(KIND, 0.0) * revisions * settings.budget_factor
        self.user_properties.append((LIMIT, budget))
        # The database is dropped in teardown, which runs under the same hard limit as the call.
        longest = time.time() - database.run_started(run) + 2 * hang.hard_limit(self)
        allowed = settings.database_stale_hours * 3600
        if longest > allowed:
            self.fail(
                MigrationFailure(
                    "setup",
                    f"the run started {time.time() - database.run_started(run):.0f}s ago, and "
                    f"this test may take {2 * hang.hard_limit(self):.0f}s more (its call and "
                    "teardown under their hard limits), past suite_database_stale_hours "
                    f"({settings.database_stale_hours:g} h): the stale cleanup of another run "
                    "could drop its database while it works. Raise suite_database_stale_hours.",
                )
            )

    def teardown(self) -> None:
        runner, self._runner = self._runner, None
        created, self._database = self._database, None
        try:
            if runner is not None:
                runner.close()
        except hang.TestHung:
            # The hang guard fails the phase with its own message once it returns.
            pass
        finally:
            if created is not None:
                database.drop_own_database(created)

    @property
    def runner(self) -> AlembicProcess:
        assert self._runner is not None
        return self._runner

    def reportinfo(self) -> tuple[Path, int | None, str]:
        return self.path, None, self.name


class OneHead(_CheckItem):
    """The chain has exactly one head."""

    def runtest(self) -> None:
        if not self._chain.revisions:
            pytest.fail(
                f"{self.shown_config}: the chain holds no revisions, so there is nothing to check",
                pytrace=False,
            )
        heads = self._chain.heads
        if len(heads) != 1:
            pytest.fail(
                f"{self.shown_config}: the chain has {len(heads)} heads, {', '.join(heads)}; it "
                "must have exactly one. Join them with a merge revision (alembic merge heads).",
                pytrace=False,
            )


class Stairway(_CheckItem):
    """From an empty database, every revision in order: upgraded to with rows in every table,
    filled,
    downgraded to what came before and upgraded to again, the schema compared at each step."""

    uses_database = True

    def runtest(self) -> None:
        raise NotImplementedError


class ModelsMatch(_CheckItem):
    """Every revision applied in a fresh database; the models compared with what they built."""

    uses_database = True

    def runtest(self) -> None:
        try:
            self._walk()
        except hang.TestHung:
            # The hang guard fails the test with its own message once the phase returns.
            return

    def _walk(self) -> None:
        revisions = self._chain.revisions
        paths = {revision.id: revision.path for revision in revisions}
        try:
            reply = self.runner.apply([revision.id for revision in revisions])
        except RunnerGone as error:
            reply = Reply(ok=False, error=str(error))
        if not reply.ok:
            self.fail(
                MigrationFailure("upgrade", reply.error, reply.revision, paths.get(reply.revision))
            )
        try:
            reply = self.runner.check()
        except RunnerGone as error:
            reply = Reply(ok=False, error=str(error))
        if not reply.ok:
            self.fail(MigrationFailure("comparison", reply.error))


def pytest_configure(config: pytest.Config) -> None:
    """Refuse a check that cannot run; add the configuration file to a run without arguments."""
    settings = config.stash.get(SETTINGS, None)
    if settings is None or not settings.migration_check:
        return
    if not _on(settings):
        raise pytest.UsageError(
            f"suite-policy: suite_migration_check = {settings.migration_check}: the generic "
            f"migration check knows `{ALEMBIC}`; leave the setting empty to keep the check off"
        )
    path = _config_path(config, settings)
    if not path.is_file():
        raise pytest.UsageError(
            f"suite-policy: suite_alembic_config names {settings.alembic_config}, which is not a "
            "file under the rootdir; name the Alembic configuration file the check reads"
        )
    if KIND not in settings.kinds:
        raise pytest.UsageError(
            f"suite-policy: suite_kinds has no `{KIND}` kind, and the tests of the migration "
            f"check are of that kind; add `{KIND}` to suite_kinds"
        )
    try:
        import alembic  # noqa: F401
        import sqlalchemy  # noqa: F401
    except ImportError as error:
        raise pytest.UsageError(
            f"suite-policy: the migration check needs Alembic and SQLAlchemy ({error}); install "
            f"{EXTRA}"
        ) from error
    _add_to_a_run_without_arguments(config, path)


def _add_to_a_run_without_arguments(config: pytest.Config, path: Path) -> None:
    here = config.invocation_params.dir
    source = config.args_source
    if source == pytest.Config.ArgsSource.ARGS:
        return
    if source == pytest.Config.ArgsSource.INVOCATION_DIR and here.resolve() != (
        config.rootpath.resolve()
    ):
        # A run from a subfolder of the rootdir runs that subfolder, as a run naming it would.
        return
    target = path.resolve()
    for argument in config.args:
        named = (here / argument.split("::", 1)[0]).resolve()
        if named == target or named in target.parents:
            return
    config.args.append(str(path))


def pytest_collect_file(file_path: Path, parent: pytest.Collector) -> MigrationChainFile | None:
    settings = parent.config.stash.get(SETTINGS, None)
    if settings is None or not _on(settings):
        return None
    if file_path.resolve() != _config_path(parent.config, settings).resolve():
        return None
    file: MigrationChainFile = MigrationChainFile.from_parent(parent, path=file_path)
    return file


def summary_lines(config: pytest.Config) -> Iterator[str]:
    """The check's lines of the report, each a deviation decided by the configuration: the check
    is off, ``models_match`` is not collected, or ``migration`` is not a required kind."""
    settings = config.stash.get(SETTINGS, None)
    if settings is None:
        return
    if not _on(settings):
        if _config_path(config, settings).is_file():
            yield (
                f"DEVIATION: the generic migration check is off although {settings.alembic_config} "
                f"is there; set suite_migration_check = {ALEMBIC} to run every revision"
            )
        return
    if not settings.migration_compare:
        yield (
            "DEVIATION: suite_migration_compare = false, so models_match is not collected and "
            "nothing compares the migrated schema with the models"
        )
    if KIND not in settings.required_kinds:
        yield (
            f"DEVIATION: {KIND} is not in suite_required_kinds, so a test of the migration check "
            "may skip without failing CI"
        )
