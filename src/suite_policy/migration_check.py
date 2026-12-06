"""The generic migration check: the product's Alembic chain, run the way production runs it.

See "The migration check" in the README.

With ``suite_migration_check = alembic`` the Alembic configuration file (``suite_alembic_config``,
``alembic.ini`` by default) is collected as a test file holding tests of the ``migration`` kind:

- ``one_head``: the chain has exactly one head;
- ``stairway``: from an empty database, every revision in the order Alembic applies them is
  upgraded to with rows in the tables, filled, downgraded to the schema it started from without
  dropping the rows the check put in, and upgraded to again with the same result;
- ``models_match``: with every revision applied in a fresh database, Alembic's comparison of the
  product's target metadata with the database finds nothing (what ``alembic check`` does).

A run without arguments (from ``testpaths``, or from the rootdir when there are none) collects the
file next to the suite's own tests — each process decides it for itself, xdist workers included;
``pytest alembic.ini`` runs the check alone, and a run that names other paths does not collect it.
The chain is read in the runner process when a test starts, so nothing of the product is imported
here; the budget of ``stairway`` and of ``models_match`` is the ``migration`` budget times the
number of revisions. Each works in a fresh database of its own (``_mig1`` and ``_mig2`` after the
process's own database name), created next to the source database and dropped afterwards, never
in the process's copy of the migrated template.

A failure names the step — ``setup``, ``upgrade``, ``rows``, ``downgrade``, ``re-upgrade`` or
``comparison`` — with the error Alembic or the database gave, and the revision and its file for a
failure of a revision, or the configuration file for a failure of no revision; it is rendered
without a traceback of the package. The stairway's deviations and its summary line travel to the
report as list-valued ``user_properties`` of its call report.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, NoReturn, TypeVar

import pytest

from suite_policy import database, hang
from suite_policy.alembic_chain import DELIBERATE_MARK, Chain, ChainUnreadable, Revision
from suite_policy.alembic_runner import AlembicProcess, Reply, RunnerGone
from suite_policy.run import LIMIT, SETTINGS, STATE, settings_of, state_of
from suite_policy.settings import Settings

if TYPE_CHECKING:
    import psycopg

    from suite_policy.row_generator import Inserted, Left, RowGenerator
    from suite_policy.schema_snapshot import Connection, Contents, Holdings, Snapshot

DEVIATION_PROPERTY = "suite_migration_deviation"
"""A ``user_property`` whose value is the list of a test's deviation lines."""
SUMMARY_PROPERTY = "suite_migration_summary"
"""A ``user_property`` whose value is the list of a test's summary lines."""
STEPS = ("setup", "upgrade", "rows", "downgrade", "re-upgrade", "comparison")
ALEMBIC = "alembic"
KIND = "migration"
EXTRA = "pytest-suite-policy[alembic]"
FORWARD_ONLY = "suite_migration_forward_only"

_Read = TypeVar("_Read")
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
        tests: list[_CheckItem] = [
            OneHead.from_parent(self, name="one_head"),
            Stairway.from_parent(self, name="stairway"),
        ]
        if settings.migration_compare:
            tests.append(ModelsMatch.from_parent(self, name="models_match"))
        for test in tests:
            test.add_marker(KIND)
            yield test


class _CheckItem(pytest.Item):
    """A test of the check: a runner from setup to teardown, and a database of its own if needed."""

    uses_database: ClassVar[bool] = False
    suffix: ClassVar[str] = _NO_DATABASE_SUFFIX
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
        process = f"{worker}_{self.suffix}"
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
        if failure is None:
            problem = self._chain_problem(settings)
            if problem:
                failure = MigrationFailure("setup", problem)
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

    def _chain_problem(self, settings: Settings) -> str:
        """What makes the chain unusable for this test, read before a missing database may skip
        it; empty when nothing does."""
        return ""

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
    filled, downgraded to what came before and upgraded to again, the schema compared at each
    step."""

    uses_database = True
    suffix = "mig1"

    def _chain_problem(self, settings: Settings) -> str:
        return forward_only_problem(self._chain, settings.migration_forward_only)

    def runtest(self) -> None:
        assert self._database is not None
        walk = _Walk(self, self._database, settings_of(self.config).migration_forward_only)
        failure: MigrationFailure | None = None
        try:
            try:
                walk.run()
            except _Stopped as stopped:
                failure = stopped.failure
            except hang.TestHung as error:
                failure = walk.interrupted(str(error))
        finally:
            left = left_deviations(walk.generator.left) if walk.generator is not None else []
            self.user_properties.append((DEVIATION_PROPERTY, [*walk.deviations, *left]))
            self.user_properties.append((SUMMARY_PROPERTY, [walk.summary()]))
        if failure is not None:
            self.fail(failure)


def forward_only_problem(chain: Chain, listed: Sequence[str]) -> str:
    """Why ``suite_migration_forward_only`` cannot hold ``listed``, or empty: every id is a
    revision of the chain, listed once, and every revision a listed one comes down from or depends
    on is listed too, so the list is the oldest part of the history."""
    known = {revision.id: revision for revision in chain.revisions}
    seen: set[str] = set()
    for name in listed:
        if name in seen:
            return f"{FORWARD_ONLY} lists {name} twice; list each revision once"
        seen.add(name)
        if name not in known:
            return f"{FORWARD_ONLY} lists {name}, which is not a revision of the chain"
    for name in listed:
        revision = known[name]
        for earlier, how in (
            *((down, "comes down from") for down in revision.down),
            *((depends, "depends on") for depends in revision.depends),
        ):
            if earlier not in seen:
                return (
                    f"{FORWARD_ONLY} lists {name} but not {earlier}, which {name} {how}; the "
                    "list may hold only the oldest part of the history, so every revision a "
                    "listed one comes down from or depends on must be listed too"
                )
    return ""


@dataclass(frozen=True)
class _KeyBlock:
    """A foreign key that kept the rows of the check's last fill from being removed one by one."""

    reason: str


@dataclass(frozen=True)
class _Moment:
    """The schema, the holdings and the contents of the database at one moment."""

    schema: Snapshot
    holdings: Holdings
    contents: Contents


class _Stopped(Exception):
    """The walk stopped at a failure."""

    def __init__(self, failure: MigrationFailure) -> None:
        super().__init__(str(failure))
        self.failure = failure


class _Walk:
    """One stairway: the revisions in the order Alembic applies them, each upgraded to, filled,
    downgraded and upgraded to again; and what the report says about it."""

    def __init__(
        self, item: Stairway, url: database.DatabaseUrl, forward_only: Sequence[str]
    ) -> None:
        self.item = item
        self.runner = item.runner
        self.url = url
        self.revisions = item._chain.revisions
        self.forward_only = set(forward_only)
        self.version_table = DEFAULT_VERSION_TABLE
        self.generator: RowGenerator | None = None
        self.deviations: list[str] = []
        self.finished: list[tuple[str, float]] = []
        self.refusals = 0
        self.emptied: list[tuple[str, list[str]]] = []
        self.started = time.perf_counter()
        self.index = -1
        self.step = "upgrade"
        self.turn_started = self.started

    # --- the walk -----------------------------------------------------------------------------

    def run(self) -> None:
        from suite_policy.row_generator import RowGenerator

        # env.py runs once before any revision, so Alembic creates its version table (and env.py
        # whatever it creates on every run) before the first schema is read.
        reply = self._command(lambda: self.runner.apply([]))
        if not reply.ok:
            self._stop("upgrade", f"env.py failed before the first revision: {reply.error}")
        self.version_table = reply.version_table or self.version_table
        self.generator = RowGenerator(self._rows_for, self.version_table)
        for index, revision in enumerate(self.revisions):
            self.index = index
            self.turn_started = time.perf_counter()
            self._turn(revision)
            self.finished.append((revision.id, time.perf_counter() - self.turn_started))

    def _turn(self, revision: Revision) -> None:
        self.step = "upgrade"
        previous, existed = self._read_schema_and_holdings()
        reply = self._apply(revision)
        if not reply.ok:
            self._stop("upgrade", reply.error, revision)
        upgraded, seeded = self._read_schema_and_holdings()
        self.step = "rows"
        inserted = self._fill(revision, previous, upgraded, _renewed(existed, seeded))
        if revision.id in self.forward_only:
            self.deviations.append(
                f"DEVIATION: stairway: revision {revision.id} is listed in {FORWARD_ONLY}, so it "
                "was upgraded with rows present and filled, but never downgraded or upgraded again"
            )
            return
        self.step = "downgrade"
        if not revision.has_downgrade:
            self._stop(
                "downgrade",
                "the revision has no downgrade function at module level, so it cannot be undone; "
                f"write one, or list a revision released before downgrades were required in "
                f"{FORWARD_ONLY}",
                revision,
            )
        self._downgrade(revision, previous, existed, seeded, inserted)
        self.step = "re-upgrade"
        reply = self._apply(revision)
        if not reply.ok:
            self._stop("re-upgrade", reply.error, revision)
        again = self._read_schema()
        differences = _differences(upgraded, again)
        if differences:
            self._stop(
                "re-upgrade",
                "the second upgrade gave a schema different from the first:\n" + differences,
                revision,
            )
        self.step = "rows"
        self._fill(revision, again, again)

    def _downgrade(
        self,
        revision: Revision,
        previous: Snapshot,
        existed: Holdings,
        seeded: Holdings,
        inserted: list[Inserted],
    ) -> None:
        """Undo the revision, judging each attempt by the reads taken right before it: a refusal
        that changed nothing is retried after removing the last fill's rows, then after emptying
        the revision's tables; a downgrade that succeeds must restore the schema and drop no data
        the check put in."""
        from suite_policy.schema_snapshot import lost_data, schema_differences

        tried = ["as it was"]
        stage = 0
        while True:
            before = self._read_everything()
            try:
                reply = self.runner.undo(revision.id)
            except RunnerGone as error:
                self._stop("downgrade", str(error), revision)
            if not reply.ok:
                after, after_contents = self._read_schema_and_contents()
                changed = schema_differences(before.schema, after) + [
                    f"rows of {table} changed"
                    for table in sorted(set(before.contents) | set(after_contents))
                    if before.contents.get(table) != after_contents.get(table)
                ]
                if changed:
                    self._stop(
                        "downgrade",
                        "the downgrade raised after it had changed the database, so its error "
                        "is not a refusal; it changed:\n"
                        + "\n".join(changed)
                        + f"\nand raised: {reply.error}",
                        revision,
                    )
                self.refusals += 1
                if stage == 2:
                    self._stop("downgrade", f"{_raised(tried)}:\n" + reply.error, revision)
                why = ""
                if stage == 0:
                    removed = self._remove(revision, inserted)
                    if isinstance(removed, str):
                        tried.append(removed)
                        stage = 1
                        continue
                    why = f"since {removed.reason} kept them from being removed one by one"
                done = f"{_raised(tried)}, " + (
                    f"the rows of the check's last fill were left in place, {why}, " if why else ""
                )
                emptied = self._empty(revision, previous, _renewed(existed, seeded), done)
                tried.append(
                    f"with the rows of the check's last fill left in place, {why}, and so {emptied}"
                    if why
                    else emptied
                )
                stage = 2
                continue
            after, remaining = self._read_schema_and_holdings()
            problems: list[str] = []
            differences = _differences(previous, after)
            if differences:
                problems.append(
                    "the schema after the downgrade differs from the schema before the "
                    "revision:\n" + differences
                )
            lost = lost_data(
                previous, before.schema, after, before.holdings, seeded, remaining, existed
            )
            if lost and revision.deliberate is None:
                problems.append(
                    "the downgrade dropped data the check put in: "
                    + ", ".join(lost)
                    + f". If dropping it is intended, declare {DELIBERATE_MARK} = "
                    '"<what happens to the data>" in the revision.'
                )
            if problems:
                self._stop("downgrade", "\n".join(problems), revision)
            if revision.deliberate is not None:
                self.deviations.append(
                    f"DEVIATION: stairway: revision {revision.id} drops data on purpose "
                    f"({revision.deliberate}): {', '.join(lost)}"
                    if lost
                    else f"DEVIATION: stairway: revision {revision.id} declares "
                    f"{DELIBERATE_MARK} ({revision.deliberate}), but its downgrade dropped no "
                    "data the check put in"
                )
            return

    def _remove(self, revision: Revision, inserted: list[Inserted]) -> str | _KeyBlock:
        """Remove the rows of the check's last fill; say what the next attempt runs with, or
        return the foreign key that kept them from being removed one by one, so they can only go
        with their tables (the second stage)."""
        import psycopg

        from suite_policy.row_generator import RowsKept, RowsMoved, delete_inserted

        tables = ", ".join(entry.table for entry in inserted) or "no table"
        problem = ""
        gone = 0
        try:
            with self._connect() as connection:
                gone = delete_inserted(connection, inserted)
        except RowsMoved as error:
            problem = f"{error}; the next attempt would be judged on rows that are not there"
        except RowsKept as error:
            problem = f"{error}; the next attempt would be judged on rows the check put in"
        except psycopg.errors.ForeignKeyViolation as error:
            diagnostics = error.diag
            constraint, table = diagnostics.constraint_name, diagnostics.table_name
            if table and diagnostics.schema_name:
                table = f"{diagnostics.schema_name}.{table}"
            if constraint and table:
                return _KeyBlock(f"the foreign key {constraint} of {table}")
            if constraint:
                return _KeyBlock(f"the foreign key {constraint}")
            return _KeyBlock("a foreign key")
        except psycopg.Error as error:
            problem = f"{error}".strip()
        if problem:
            self._stop(
                "downgrade",
                "the downgrade refused, and removing the rows the check's last fill put into "
                f"{tables} failed: {problem}",
                revision,
            )
        count = sum(len(entry.rows) for entry in inserted)
        if not count:
            return "with nothing to remove, since the check's last fill put in no rows"
        if not gone:
            return f"with the {count} rows of the check's last fill removed from {tables}"
        if gone == count:
            return (
                f"with nothing to remove, since the {count} rows of the check's last fill in "
                f"{tables} were already gone (the product's own trigger or key removed them)"
            )
        return (
            f"with the {count - gone} rows of the check's last fill still there removed from "
            f"{tables}, and {gone} already gone (the product's own trigger or key removed them)"
        )

    def _empty(
        self, revision: Revision, previous: Snapshot, renewed: Sequence[str], done: str
    ) -> str:
        """Empty the tables the revision created — by name or anew under an old one (``renewed``)
        — or changed; say what the next attempt runs with. ``done`` says what happened before, and
        opens the failure text."""
        import psycopg

        from suite_policy.row_generator import emptied_oids, empty_tables
        from suite_policy.schema_snapshot import changed_tables

        current = self._read_schema()
        tables = [
            table
            for table in dict.fromkeys([*changed_tables(previous, current), *renewed])
            if table != self.version_table
        ]
        try:
            with self._connect() as connection:
                emptied = empty_tables(connection, tables)
                if self.generator is not None:
                    for oid in emptied_oids(connection, emptied):
                        self.generator.emptied.setdefault(oid, revision.id)
        except psycopg.Error as error:
            self._stop(
                "downgrade",
                f"{done}and emptying the revision's tables ({', '.join(tables) or 'none'}) "
                f"failed: {error}",
                revision,
            )
        if not emptied:
            return "with nothing to empty, since the revision created or changed no table"
        self.emptied.append((revision.id, emptied))
        return f"with {', '.join(emptied)} emptied"

    def _fill(
        self,
        revision: Revision,
        previous: Snapshot,
        current: Snapshot,
        renewed: Sequence[str] = (),
    ) -> list[Inserted]:
        from suite_policy.row_generator import CannotFill

        assert self.generator is not None
        try:
            with self._connect() as connection:
                tables = self.generator.tables_to_fill(connection, previous, current, renewed)
                return self.generator.fill(connection, revision.id, tables)
        except CannotFill as error:
            self._stop("rows", f"cannot put a row into {error.table}: {error.reason}", revision)

    def _rows_for(self, revision: str, table: str, serial: int) -> list[dict[str, object]] | None:
        answer: list[dict[str, object]] | None = self.item.config.hook.pytest_suite_migration_rows(
            revision=revision, table=table, serial=serial
        )
        return answer

    # --- the runner and the database ----------------------------------------------------------

    def _command(self, command: Callable[[], Reply]) -> Reply:
        try:
            return command()
        except RunnerGone as error:
            return Reply(ok=False, error=str(error))

    def _apply(self, revision: Revision) -> Reply:
        reply = self._command(lambda: self.runner.apply([revision.id]))
        if reply.version_table:
            self.version_table = reply.version_table
        return reply

    def _connect(self) -> psycopg.Connection[tuple[object, ...]]:
        import psycopg

        return psycopg.connect(self.url.libpq, autocommit=True)

    def _read_schema(self) -> Snapshot:
        from suite_policy.schema_snapshot import read_schema

        return self._in_one_read(lambda connection: read_schema(connection, self.version_table))

    def _read_schema_and_holdings(self) -> tuple[Snapshot, Holdings]:
        from suite_policy.schema_snapshot import read_holdings, read_schema

        return self._in_one_read(
            lambda connection: (
                read_schema(connection, self.version_table),
                read_holdings(connection, self.version_table),
            )
        )

    def _read_schema_and_contents(self) -> tuple[Snapshot, Contents]:
        from suite_policy.schema_snapshot import read_contents, read_schema

        return self._in_one_read(
            lambda connection: (
                read_schema(connection, self.version_table),
                read_contents(connection, self.version_table),
            )
        )

    def _read_everything(self) -> _Moment:
        from suite_policy.schema_snapshot import read_contents, read_holdings, read_schema

        return self._in_one_read(
            lambda connection: _Moment(
                schema=read_schema(connection, self.version_table),
                holdings=read_holdings(connection, self.version_table),
                contents=read_contents(connection, self.version_table),
            )
        )

    def _in_one_read(self, read: Callable[[Connection], _Read]) -> _Read:
        """What ``read`` finds in the database now, in one read-only ``REPEATABLE READ``
        transaction, so its parts describe one moment."""
        import psycopg

        with psycopg.connect(self.url.libpq) as connection:
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            connection.read_only = True
            found = read(connection)
            connection.rollback()
        return found

    # --- what the report says -----------------------------------------------------------------

    def _stop(self, step: str, detail: str, revision: Revision | None = None) -> NoReturn:
        raise _Stopped(
            MigrationFailure(
                step,
                detail + self._context(),
                revision.id if revision else "",
                revision.path if revision else None,
            )
        )

    def _context(self) -> str:
        lines: list[str] = []
        unchecked = [revision.id for revision in self.revisions[self.index + 1 :]]
        if unchecked:
            lines.append(f"not checked: {', '.join(unchecked)}")
        if self.emptied:
            lines.append(
                "emptied earlier by the walk: "
                + "; ".join(
                    f"at {revision}: {', '.join(tables)}" for revision, tables in self.emptied
                )
            )
        return "".join(f"\n{line}" for line in lines)

    def interrupted(self, message: str) -> MigrationFailure:
        revision = self.revisions[self.index] if 0 <= self.index < len(self.revisions) else None
        done = ", ".join(f"{name} {seconds:.2f}s" for name, seconds in self.finished)
        where = f"step {self.step} of revision {revision.id}" if revision else "before the walk"
        detail = (
            f"interrupted in {where}: {message}\nrevisions finished: {done or 'none'}"
            + self._context()
        )
        return MigrationFailure(
            self.step, detail, revision.id if revision else "", revision.path if revision else None
        )

    def summary(self) -> str:
        seconds = time.perf_counter() - self.started
        slowest = max(self.finished, key=lambda finished: finished[1], default=None)
        slowest_text = f"{slowest[0]} {slowest[1]:.2f}s" if slowest else "none"
        return (
            f"stairway: {len(self.finished)} of {len(self.revisions)} revisions walked in "
            f"{seconds:.2f}s, {self.refusals} refusals; slowest revision {slowest_text}"
        )


DEFAULT_VERSION_TABLE = "public.alembic_version"


def left_deviations(left: Sequence[Left]) -> list[str]:
    """The report lines for the tables fills left as they were: one per ``(cause, table, detail,
    emptied_at, target_emptied_at)``, listing the revisions, in the order each first
    appeared."""
    grouped: dict[tuple[str, str, str, str | None, str | None], list[str]] = {}
    for entry in left:
        revisions = grouped.setdefault(
            (entry.cause, entry.table, entry.detail, entry.emptied_at, entry.target_emptied_at), []
        )
        if entry.revision not in revisions:
            revisions.append(entry.revision)
    return [
        _left_line(cause, table, detail, emptied_at, target_emptied_at, revisions)
        for (cause, table, detail, emptied_at, target_emptied_at), revisions in grouped.items()
    ]


def _left_line(
    cause: str,
    table: str,
    detail: str,
    emptied_at: str | None,
    target_emptied_at: str | None,
    revisions: Sequence[str],
) -> str:
    from suite_policy.row_generator import HOOK

    at = ("revision " if len(revisions) == 1 else "revisions ") + ", ".join(revisions)
    if cause == "hook":
        return (
            f"DEVIATION: stairway: the hook {HOOK} gave no rows for {table} at {at}, so it was "
            "left as it was"
        )
    state = (
        "as it was"
        if emptied_at is None
        else f"empty, as the check's own cleanup left it at revision {emptied_at}"
    )
    if cause == "key":
        return (
            f"DEVIATION: stairway: {table} was left {state} at {at}, since its keys need a new "
            f"row in {detail}, which {detail} does not take"
            + (
                ""
                if target_emptied_at is None
                else f", as the check's own cleanup emptied it at revision {target_emptied_at}, so "
                f"{table} is not checked for lost data at those revisions"
            )
        )
    ask = (
        f"if it can take no more rows, answer [] for it from the hook {HOOK}, otherwise give a row "
        "it accepts"
        if emptied_at is None
        else "it holds no rows only because of the check's own cleanup: a row it accepts next "
        f"to the rows it held, from the hook {HOOK}, keeps the tables keyed to it checked, and "
        "a table that admits a single row has no such row"
    )
    return (
        f"DEVIATION: stairway: {table} was left {state} at {at}, since the database refused the "
        f"check's row on {detail}; {ask}"
    )


def _raised(tried: Sequence[str]) -> str:
    """``the downgrade raised as it was, again …, and again …``: every attempt that refused, by what
    it ran with."""
    again = [f"again {how}" for how in tried[1:]]
    if again:
        again[-1] = f"and {again[-1]}"
    return "the downgrade raised " + ", ".join([tried[0], *again])


def _renewed(existed: Holdings, upgraded: Holdings) -> list[str]:
    """The tables whose identity the upgrade gave them anew, whatever their names: the revision
    created them, so they are filled with the check's rows, and emptied in the second cleanup stage,
    as tables it created by name are."""
    earlier = set(existed.identity.values())
    return [table for table in upgraded.own if upgraded.identity[table] not in earlier]


def _differences(expected: Snapshot, actual: Snapshot) -> str:
    from suite_policy.schema_snapshot import schema_differences

    return "\n".join(schema_differences(expected, actual))


class ModelsMatch(_CheckItem):
    """Every revision applied in a fresh database; the models compared with what they built."""

    uses_database = True
    suffix = "mig2"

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
    """The check's lines of the report: the deviations decided by the configuration (the check is
    off, ``models_match`` is not collected, ``migration`` is not a required kind), then the
    stairway's deviations and its summary line, gathered from its call report."""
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
    state = config.stash.get(STATE, None)
    if state is not None:
        yield from state.migration_deviations
        yield from state.migration_summary
