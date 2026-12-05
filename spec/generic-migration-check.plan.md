# The generic migration check

## Task and why

A product's Alembic migrations are today checked only by the tests written for each migration. Nothing runs every
revision of the chain the way production runs it, so a broken revision — an upgrade that fails with data present,
a downgrade that leaves the schema different, a downgrade that drops data instead of refusing, a model change with
no migration, two heads — is found at deploy. This task ships one check over the whole chain in the package, so no
product writes its own copy, and so a revision written by hand, by an agent or by a library that generates revisions
into the chain is exercised before it ships.

The rules it holds:

- every migration has a downgrade, and running it proves it restores the schema the revision started from, and
  refuses rather than drop a table or column that holds data put there after the revision's upgrade (whether it
  undoes the revision's changes to rows is not proved: Out of scope);
- a downgrade that would drop data the previous release cannot read refuses before it changes the schema;
- the schema the migrations build matches the product's models;
- an Alembic chain has exactly one head;
- one generic test over all revisions upgrades each with rows in it, downgrades it and upgrades it again.

The package has no design layer; this is a plugin feature, placed in the package's existing structure.

## Parts

The task ships in two parts, each tested, reviewed and merged on its own. The rest of this plan describes the
whole check; this section says what belongs to which part. Whatever a part does not use is not in it: settings,
the hook, modules, fields and commands arrive with the code that reads them.

### Part 1 — `one_head` and `models_match` (version 0.7.0)

What it ships:

- the settings `suite_migration_check`, `suite_alembic_config` and `suite_migration_compare`, and their validation;
- collection of the configuration file with two tests, `one_head` and `models_match`, of kind `migration`;
- `alembic_chain.py`: `Revision(id, down, path)`, `Chain`, `ChainUnreadable`, `read_chain`;
- `alembic_runner.py` with the commands `chain`, `apply` and `check`, the protocol, the bootstrap, the end, and
  the guard that proves every command landed in the check's database. Only `MigrationStep.upgrade_from_script`
  is required of Alembic. A failed `apply` reply names the revision whose step failed (`Reply.revision`);
- the setup sequence of Contract for `models_match` (database `_mig2`), and for `one_head` its steps 2–3 without
  a database. Step 3 fails only for an unreadable chain;
- the check's own database: created, dropped in teardown, and recognised by the stale cleanup
  (`…_(?:gw\d+|main|tmpl)(?:_mig2)?$`);
- `RunState.base_url`;
- the report lines of part 1, all of them configuration-level and printed by `summary_lines` once per run: the
  check is off (1), `models_match` is not collected (29), `migration` is not a required kind (8);
- steps `setup`, `upgrade` and `comparison`; an upgrade that fails in `models_match` names its revision and file;
- the extra and the dev dependency, README (with "What it does not do yet" keeping a line on the stairway) and
  CHANGELOG.

Criteria, as far as they concern `one_head` and `models_match`:

| Criterion | In part 1 |
|---|---|
| 1, 3, 4, 5, 6, 11 | whole |
| 2 | whole, with `one_head` and `models_match` as the collected tests |
| 7 | whole; "every collected test" is `one_head` and `models_match` |
| 8 | `models_match` skips; the required-kind deviation |
| 9, 10 | for `models_match` and its `_mig2` database |
| 12, 13, 13a | proved through `models_match`; `env.py` variants are synchronous |
| 28, 29 | whole |
| 30 | through `models_match` |
| 31 | step and error with no traceback; the configuration file for a failure of no revision; `one_head` and `comparison` name the heads; an `upgrade` failure in `models_match` names the revision and its file |
| 32 | the budget of `models_match`, and the stale bound at setup |
| 35 | under `-n 2`: both tests pass, no database is left, each report line is printed once |
| 36 | the order of steps 3 and 4 for `models_match` |

Requirements held: 1–6, 18, 19, and 22 as far as 31 goes here.

### Part 2 — `stairway` (version 0.8.0)

What it adds: the third test and everything only it uses — `schema_snapshot.py`, `row_generator.py`, the hook
`pytest_suite_migration_rows`, the setting `suite_migration_forward_only`, the marker `DESTRUCTIVE_DOWNGRADE`,
the `undo` command and `MigrationStep.downgrade_from_script`, the version table in replies, `Revision.depends`,
`deliberate` and `has_downgrade`, the `_mig1` database and its name in the stale cleanup, the list-valued report
properties and the aggregator reading them, the summary line, and steps `rows`, `downgrade` and `re-upgrade`.

Criteria: 14–27, 33, 34; from 31 the rest (unchecked revisions, emptied tables, cleanup failures); from 32 the
budget of `stairway`, the summary line and the revision times; from 35 the stairway under `-n 2` with the
deviations of 20 and 34; criteria 2, 7, 8, 9, 13 and 36 extended to `stairway`. README loses the stairway line from
"What it does not do yet".

## Modules and files affected

New modules in `src/suite_policy/`, one concern each, next to `database.py` and `footprint.py`:

- `migration_check.py` — the pytest side: settings validation, collection of the Alembic configuration file, the
  three tests, the stairway walk, the report lines. Entry point `suite_policy_migration_check`.
- `alembic_chain.py` — the revisions of a chain as data, the deliberate-drop marker read from a revision's source,
  and the reading of the chain (run inside the runner process).
- `alembic_runner.py` — Alembic driven from a second process bound to the check's database, and the client the test
  process drives it with.
- `schema_snapshot.py` — schema snapshot, holdings and row contents read from PostgreSQL's catalogue; differences;
  lost data.
- `row_generator.py` — rows put into the tables, the product's hook first.

Changed:

- `settings.py` — four settings (below; declared already).
- `hooks.py` — `pytest_suite_migration_rows` (declared already).
- `run.py` — `RunState` keeps the source database URL (`base_url`), and the check's deviations and summary lines
  gathered from reports.
- `plugin.py` — keeps `base_url`; the aggregator reads the check's report properties from call reports; the report
  yields the check's lines.
- `database.py` — names for the check's databases, recognised by the stale cleanup.
- `pyproject.toml` — version `0.7.0`; extra `alembic = ["psycopg[binary]>=3.1", "sqlalchemy>=2.0", "alembic>=1.19"]` (see Contract);
  `alembic` in the dev group; the entry point. `uv.lock` follows.
- `README.md` — a rule section "The migration check", the settings, the hook, the marker, the report; "What it does
  not do yet" loses the migration line and gains the limits below. `CHANGELOG.md` — `0.7.0`.
- `tests/` — the Alembic projects the check is proved on, and their tests.

## Contract (interface)

Stub files:

- `src/suite_policy/migration_check.py` — `MigrationChainFile`; items `OneHead`, `Stairway`, `ModelsMatch`;
  `MigrationFailure`; `pytest_configure`, `pytest_collect_file`, `summary_lines`; `DEVIATION_PROPERTY`,
  `SUMMARY_PROPERTY`, `STEPS`.
- `src/suite_policy/alembic_chain.py` — `Revision`, `Chain`, `ChainUnreadable`, `read_chain`, `deliberate_reason`,
  `DELIBERATE_MARK`.
- `src/suite_policy/alembic_runner.py` — `Reply`, `AlembicProcess` (`chain`, `apply`, `undo`, `check`, `close`),
  `RunnerGone`, `main`.
- `src/suite_policy/schema_snapshot.py` — `Snapshot`, `Holdings`, `read_schema`, `schema_differences`,
  `read_holdings`, `read_contents`, `lost_data`, `tables_of`.
- `src/suite_policy/row_generator.py` — `RowsFor`, `CannotFill`, `RowsMoved`, `RowsKept`, `Inserted`, `RowGenerator`,
  `delete_inserted`,
  `empty_tables`.

The product-facing contract (the README is its reference):

- Settings in `[tool.pytest.ini_options]`:
  - `suite_migration_check` — empty (off, the default) or `alembic`;
  - `suite_alembic_config` — the Alembic configuration file, relative to the rootdir; default `alembic.ini`;
  - `suite_migration_compare` — `true` (default); `false` leaves the comparison with the models out, and the report
    prints a deviation;
  - `suite_migration_forward_only` — ids of revisions released before downgrades were required. The walk upgrades
    them with rows present and does not undo them; each is a deviation in the report. Default none.
- Hook `pytest_suite_migration_rows(revision: str, table: str, serial: int) -> list[dict[str, object]] | None`,
  first result wins. `table` is `schema.table`. Asked once per table per fill. `serial` is a number the walk never
  gives twice, for the product to make its own unique values from. `None`: the generator fills the table. A list:
  those rows, each overriding the generated values of the columns it names; a value is anything psycopg sends, cast
  to the column's type. An empty list, or rows the database refuses, fail step `rows`.
- Marker in a revision file: a module-level `DESTRUCTIVE_DOWNGRADE = "<what happens to the data>"` (plain or
  annotated assignment of a non-empty string literal), read from the source with `ast`.
- Node ids: `<config file>::one_head`, `::stairway`, `::models_match`; each carries the `migration` marker.

Decisions that shaped the contract:

- **Alembic runs in a second process, and only there.** The product's `env.py` reads its URL from the environment,
  from a settings object it may cache at import, or from `sqlalchemy.url`. In the test process all of these already
  point at the process's own database. So Alembic — reading the chain included, since revision modules may import
  product code — runs only in a runner process in which no variable of `suite_database_env`, and not
  `sqlalchemy.url`, names the process's own database. How a test starts it is the setup sequence below; every other
  place in this plan refers to it.
- **The setup sequence of a test of the check** (in the item's `setup`, inside pytest's setup phase):
  1. Compute, without connecting: the check's database URL, `RunState.base_url` with the name
     `own_database_name(base, run, "<process>_mig1")` for `stairway` or `_mig2` for `models_match`, when the run has
     a test database; otherwise none. `one_head` never has one.
  2. Start one runner (`python -m suite_policy.alembic_runner`) with the working directory at the rootdir and the
     test process's environment as it is at that moment — the product's variables were removed when the session
     started, and what the product's `conftest.py` set since then stays. Each set variable of `suite_database_env`
     is replaced by the check's URL, spelled as the source variable is, or removed when there is none;
     `SUITE_POLICY_MIGRATION_URL` is set to the check's URL, or removed when there is none; and
     `-c lock_timeout=<suite_lock_timeout>` is appended to `PGOPTIONS`. The runner is started as
     `python -m suite_policy.alembic_runner <config path>`. Other variables are inherited as they are:
     one the product's `conftest.py` copied from the process's database URL still names it, and the guard below
     stops the first command, saying to list that variable in `suite_database_env`. The runner builds Alembic's
     `Config` from the file and sets its main option `sqlalchemy.url` to the check's URL with every `%` doubled
     (the option goes through `ConfigParser` interpolation, so a percent-encoded password survives), overriding the
     ini's value, so an `env.py` that reads that option finds the check's database too.
  3. The runner reads the chain; it connects to nothing. An unreadable chain, a doubled marker, or a forward-only
     list that names an unknown revision, names one twice, or is not closed downward fails step `setup`.
  4. Without a test database, `stairway` and `models_match` skip here.
  5. Create the check's database (`database.create_own_database`); a name already taken fails `setup`.
  6. Append the test's limit to its properties: the `migration` budget times the number of revisions times
     `SUITE_BUDGET_FACTOR`. `hang.py` computes each phase's hard limit when the phase starts, so the call phase gets
     it, while the setup phase ran under the collection-time limit (never under 30 s). The stale cleanup ages a
     database by the run's stamp in its name, so if the time since the run started plus the call's hard limit plus
     the teardown's (the database is dropped in teardown) exceeds `suite_database_stale_hours`, `setup` fails,
     saying to raise that setting.
  The walk then runs in `runtest` with the same runner. Cleanup lives in the item's teardown only: pytest registers
  a node's teardown before calling its setup, so it runs after a setup that failed or skipped too. It closes the
  runner if step 2 started one, then drops the database if step 5 created it (`database.drop_own_database`), each
  at most once, whatever the outcome.
- **Every command proves where it landed.** `apply` and `undo` run the product's `env.py` with a step function of
  the check's own, which asks the migration connection for `current_database()` before any step. If that is not
  the check's database, it raises inside the migration's transaction, so no migration step runs there, and the
  reply names both databases. What `env.py` or Alembic do before the step function is called (Alembic creates its
  version table in a database that has none) is outside the check's reach. `check` is the runner's own: it runs
  `env.py` with a function of the check's that guards the migration connection the same way and then compares the
  product's target metadata with it through Alembic's autogenerate API, as `alembic check` does; so the
  comparison reads the connection the guard proved. Every reply names Alembic's version table (`version_table`,
  `version_table_schema`, from the migration context).
- **Undoing exactly one revision.** `undo r` runs one Alembic downgrade step built from `r`'s script
  (`MigrationStep.downgrade_from_script`). It leaves every other applied revision as it was: a merge revision
  un-merges into its parents, a revision on one branch leaves the other branch applied, and a first revision of a
  second base leaves the first base applied. This was tried on Alembic 1.19 with two bases, a branch and two merges.
  `alembic downgrade <rev>@-1` reports an ambiguous walk at merges. `apply [r…]` runs upgrade steps the same way.
  The step API (`MigrationStep`, a step function passed through `EnvironmentContext`) is Alembic's own but not its
  documented command surface, so the extra's floor is 1.19, the version it was tried on. Supported are the versions
  the package's CI ran: the locked one on Python 3.12 and 3.13, and the newest release, in a CI job that upgrades
  Alembic past the lock. A product may still install a newer Alembic than any CI ran; if it lacks
  `MigrationStep.upgrade_from_script` or `downgrade_from_script`, the runner fails step `setup` naming the installed
  Alembic version and 1.19 as the version tried.
- **The protocol.** JSON lines. The runner duplicates descriptor 1 for the protocol and points descriptor 1 at
  descriptor 2, so a `print` in `env.py` or a C extension cannot corrupt it. The test process drains the runner's
  standard error on a thread into a bounded buffer of its last lines, which are added to an error.
- **The runner's end.** `close()` closes the runner's input, waits up to 2 s, terminates it, waits up to 5 s, then
  kills it. The check's database is dropped only after the runner has exited. A runner whose test process died
  finishes its current command, reads the end of its input and exits; the database it leaves is dropped by the stale
  cleanup.
- **State and report.** `RunState` gains `base_url: DatabaseUrl | None` (the source database URL as the product
  gave it, set in `plugin.py`'s `_set_up_database` on every process that has a test database), and
  `migration_deviations: list[str]` and `migration_summary: list[str]`, owned by the aggregator. Each test of the
  check records its deviation and summary lines once, as two `user_properties` whose values are lists of lines
  (`DEVIATION_PROPERTY`, `SUMMARY_PROPERTY`; the aggregator keys properties by name, so a repeated name would keep
  only the last), set during the call in a `finally`, so
  they are recorded whether the call passes, fails or is interrupted by its hard limit. The aggregator reads
  them from call reports only (`report.when == "call"`), so each line arrives once per test, from a worker or from
  the single process, and is printed once.
- **Names.** `database._OWN_NAME` accepts an optional `_mig1` or `_mig2` after the process part
  (`…_(?:gw\d+|main|tmpl)(?:_mig[12])?$`), so the stale cleanup recognises the check's databases by the same age
  rule.
- **One actor at a time on the check's database.** Only the runner and the test process ever connect to it, and
  never at once: runner commands are synchronous, and the test process opens its connections only between them.
  Each read set (schema, holdings, contents) runs in one read-only `REPEATABLE READ` transaction, so its parts
  describe one state; fills and cleanups run as the next paragraph says. Every connection of the test process is
  closed before the next runner command. The stale cleanup, of this run or of any other run on the server, cannot
  reach the database while it is in use: it ages a database by the run stamp in its name, and setup step 6 refuses
  a walk that could end after that age passes `suite_database_stale_hours`.
- **Fill and cleanup transactions** (the one place that describes them; every other place refers here).
  - One fill (Approach steps 2 and 5) is one transaction under `SET CONSTRAINTS ALL DEFERRED`, so a cycle of
    deferrable keys closes within it.
  - The first cleanup stage removes the rows of one fill in one transaction under the same setting, so removing one
    side of such a cycle never leaves the other side dangling at a commit. The second stage is one
    `TRUNCATE … CASCADE` statement.
  - A database error in either, raised at an insert, a delete or at the commit where a deferred key is checked,
    rolls the whole transaction back. The failure names the table the error's diagnostics name (its table or
    constraint), never merely the table being written when the error arrived. A foreign key error in the first
    cleanup stage is not a failure: the walk goes on to the second stage (D27).
- **Alembic's version table.** Until the runner first names it, the check takes `public.alembic_version`; the
  first read before any upgrade is of an empty database, where no table is excluded or compared yet. From the first
  reply on, every read and fill takes the name the reply carries.
- **What counts as a refusal.** Only an `undo` that the runner answers with an error from Alembic or the database
  can be a refusal. A runner that exits or breaks the protocol (`RunnerGone`), and an interruption by the hard
  limit, fail step `downgrade` as they are, and are never retried.
- **Read order behind every failure line.** The text of a failure is built from the reads that decided it: the
  schema, holdings and contents read immediately before the downgrade attempt that raised or succeeded, and the reads
  right after it.
- **Keys and their scope.**
  - The generator's values of types with room for it (numbers, text, dates and times, intervals, UUIDs, byte
    strings, JSON, arrays and network addresses) are unique across one walk in one database, from one counter.
    `serial` comes from the same counter. Booleans and enum values take the first value of their domain and are
    not unique; a unique constraint on one fails `rows` as in 25 unless the hook covers it. A foreign key takes a
    key of the referenced table; when the key is under a unique constraint (one-to-one), it takes a referenced row
    no row points to yet, and when there is none, the generator first puts a new row into the referenced table in
    the same fill.
  - Hook values are the product's, unique in the scope the product's own constraints set; the check adds none and
    never updates or merges a row. The hook is asked again when a table is refilled, so a row it returns again
    with the same unique key, whatever its other fields, is refused by the database and fails `rows`, naming the
    table; `serial` is there to make each answer new.
  - Database names are `<base>_<run>_<process>_mig1` (stairway) and `_mig2` (models). They are unique per run,
    process and test, and computed by the existing `own_database_name`. A name already taken is refused, never
    reused.
  - `suite_migration_forward_only` ids are the product's, unique, and must be revisions of the chain; the list must
    be closed downward (every revision a listed one comes down from or depends on, through `depends_on`, is listed
    too). Anything else fails `setup`.
- **Contents and time.** The check gives no meaning to the product's times: generated values are fixture data of
  the column's own type, and hook values are the product's. The rule that operational time is aware and in UTC
  does not apply to them: they are column data, not time the check keeps. Contents are each table's row count and the `md5` of
  the sorted `md5` digests of its rows' text; the digests have a fixed length, so the joined text is unambiguous and
  two different sets of rows do not compare equal by accident. They are compared only between two reads in one process, on connections with the same
  session settings and the zone the package pins, so a value's text form is the same in both. Generated `timestamptz`
  values carry an explicit `+00:00`; generated naive timestamps are column data of the product's own type, not
  time the check keeps. A `timestamptz` holds an instant whatever offset a hook value or a default carries, and a
  naive value given for it is read in the zone the package pins, so every read renders it the same; the check never
  compares text the runner produced. The check keeps no wall-clock time: every time it reports is a duration from
  `time.perf_counter`, and no timestamp crosses the runner protocol.
- **The marker read.** Only a module-level assignment counts, plain or annotated, of a non-empty string literal. One
  inside a function, a class or a conditional block is not a declaration. Two module-level assignments fail the
  stairway at `setup`, naming the file.

## Requirements checklist

What the feature must do for the people who turn it on, and where each is held.

| # | Requirement | Held by |
|---|---|---|
| 1 | A product that did not turn the check on: its tests, outcomes and exit status are unchanged; the report adds one deviation line only when an Alembic configuration is present | 1 |
| 2 | Incomplete or wrong settings fail loudly | 3, 4, 5, 6 |
| 3 | The chain runs through the product's own `env.py` and configuration | 12, 13 |
| 4 | Own database, nothing left behind, also after a failure | 9, 10 |
| 5 | No database: a required-kind skip, failing CI | 8 |
| 6 | Two heads fail with both ids; an empty chain | 7 (an empty chain fails: a check over a set states the set is not empty) |
| 7 | Branches and merges pass | 15 |
| 8 | Each upgrade runs with rows of earlier revisions present | 14, 16 |
| 9 | Downgrade compared with the state before; re-upgrade with the first upgrade | 17, 18 |
| 10 | Enum types, sequences, defaults, check constraints compared | 17 |
| 11 | A downgrade that drops a table or column with rows fails | 19 |
| 12 | Is a `create_table` downgrade destructive? | 19: yes for rows the check put in; rows the revision itself seeded are its own to remove |
| 13 | A downgrade that deletes rows or narrows a type without dropping; a data-only revision whose downgrade does not undo its data | not held: whether a downgrade should delete, keep or restore rows depends on what the rows mean to the product, which the check cannot see; README "What it does not do yet" |
| 14 | A refusal is verified, then the downgrade must pass on empty tables | 21, 22, 23 |
| 15 | A deliberate refusal versus an accidental exception | 21–23: any exception counts as a refusal only if it changed nothing and the downgrade then passes once the rows are gone; the report counts refusals |
| 16 | An empty downgrade noticed | 17 for a revision that changes the schema; 23 for a revision with no `downgrade` function. An empty downgrade of a revision that changes no schema has nothing to undo |
| 17 | A deliberate drop is declared in the revision and reported | 20 (a declaration covers the whole revision; one that dropped nothing is reported as such) |
| 18 | Models compared at the heads, differences listed | 28 |
| 19 | Objects the models do not own can be excluded | 28, through `env.py`'s own `include_object` |
| 20 | Rows satisfy types, NOT NULL, keys, uniqueness; unfillable tables fail by name | 24, 25 |
| 21 | The hook knows the revision; failing hook rows fail | 26, 27 |
| 22 | Every failure names revision, step and error; unchecked revisions are named | 31 |
| 23 | Products with released revisions that break the rule can turn the check on | 34 |
| 24 | Time: where it went, also when interrupted | 32, 33 |

## Acceptance criteria

Every criterion is proved on small Alembic projects in the package's tests, run as inner suites on the stack's
PostgreSQL.

Turning it on

1. Without `suite_migration_check`, in a project with an `alembic.ini` and a few tests: the collected node ids are
   exactly those tests, the outcome counts and exit status are theirs, and the report's only line about the check
   is a deviation saying the generic migration check is off. Without the file, the report says nothing about the
   check.
2. With `suite_migration_check = alembic`:
   - a run without arguments collects `one_head`, `stairway` and `models_match` once, under the configuration file.
     "Without arguments" means from `testpaths`, or from the rootdir itself when there are none;
   - `pytest alembic.ini` collects only them;
   - a run naming another path (`pytest tests/unit`) does not collect them;
   - `-m "not migration"` deselects them;
   - each is of kind `migration`.
3. A value of `suite_migration_check` other than empty or `alembic` refuses the run naming the setting.
4. A `suite_alembic_config` that is not a file refuses the run naming the path. A configuration in a subfolder,
   named by the setting, is used, and its relative `script_location` is resolved from the rootdir, as the command
   line run from the rootdir would.
5. `suite_kinds` without `migration` refuses the run while the check is on.
6. With the check on and Alembic or SQLAlchemy not importable, the run is refused with the extra to install.
7. `one_head` passes for a chain with one head. It fails for two heads, naming both ids, and for a chain with no
   revisions. It needs no database. A chain Alembic cannot read (a revision that does not import) fails every
   collected test of the check at step `setup` with Alembic's error, also without a test database, since setup
   step 3 runs before the skip of step 4 (criterion 36); `models_match` is not among them when it is not collected
   (29). The rest of the suite runs.
8. Without a test database, `stairway` and `models_match` skip, naming the variable to set, so CI fails as for any
   required-kind skip. When the product's `suite_required_kinds` leaves `migration` out, the report prints a
   deviation saying the check may skip without failing CI.
9. `stairway` and `models_match` each work in a fresh database created on the test server. It is dropped afterwards,
   also when the test fails or is interrupted. A run leaves no database behind, and the process's own database is
   not migrated by the check.
10. The check's database names are recognised by the stale cleanup: one left by a killed run older than
    `suite_database_stale_hours` is dropped.
11. With the check on and `suite_migrate = none`, the check runs.
12. The migration environment finds the check's database however it looks for it. Three `env.py` variants all
    migrate the check's database: one reading only `DATABASE_URL`, one reading a URL cached by a settings module at
    import, and one using `sqlalchemy.url` from the ini file, which names another database.
13. An `env.py` that connects to a database other than the check's fails at the first command, naming both
    databases, and no revision's upgrade runs there: none of the tables the revisions create appears in it. `models_match` is
    guarded the same way.
13a. The runner's environment is the test process's at the test's start with only these changes: every set variable
    of `suite_database_env` names the check's database; `SUITE_POLICY_MIGRATION_URL` names it too, or is absent
    without a database; `PGOPTIONS` holds any options it had before plus
    `-c lock_timeout=<suite_lock_timeout>`. A variable the session removed at its start is absent; one the product's
    `conftest.py` set later is present. An `env.py` reading such a variable that holds the process's own URL fails
    as in 13, and the message says to list the variable in `suite_database_env`.

The stairway

14. A correct chain passes. It has a table, a column added to it, a table with a foreign key to it, an enum type, a
    data migration that inserts rows using a serial key's default, a table created and seeded by one revision whose
    downgrade drops it, and downgrades that refuse while rows the check put in are present.
15. A chain with two bases, a branch and a merge revision passes; every revision, the merge included, is undone on its
    own, and the version table after each undo equals the one before the revision.
16. An upgrade that fails because rows are present fails with the revision, step `upgrade` and the database's error.
    The planted case adds a `NOT NULL` column without a default to a table that holds a row.
17. A downgrade after which the schema differs from the schema before the revision fails with step `downgrade` and
    the differing lines. Planted cases: an empty downgrade of a revision that created a table, and a downgrade that
    leaves an enum type behind.
    - Compared: schemas, extensions with their version, tables (partitioning included), columns with type,
      nullability, default, identity and generation, constraints, indexes, enum and other types, sequences (their
      definition), views, functions, triggers, and the rows of the version table.
    - Not compared: column order, sequence positions, objects owned by extensions, system schemas.
18. A second upgrade that fails, or that gives a schema different from the first upgrade, fails with step
    `re-upgrade` and the error or the differing lines. The planted case is a default computed when the upgrade ran.
19. A downgrade that succeeds and drops a table or a column that held data the check put in fails with step
    `downgrade`, naming each one with how much it held. A table or column that existed before the revision counts
    every row or value it held. One the revision created counts only what was added after its upgrade, so rows it
    seeded are its own to remove. A column is seen to have held data because the generator gives nullable columns
    values too. A table or column the downgrade drops and creates again with the same definition counts as dropped:
    holdings carry each table's `oid` and each column's `attnum`, and an object whose identity changed lost what it
    held (planted case: a type change undone by dropping and re-adding the column).
20. The same revision with `DESTRUCTIVE_DOWNGRADE = "<reason>"` passes, and the report prints a deviation with the
    revision, what it dropped and the reason. A revision that declares it and dropped nothing is reported as such.
    An empty string is not a declaration.
21. A downgrade that raises, having changed neither the schema nor any row, counts as a refusal. The check removes
    the rows its last fill put in and tries again. If it raises again unchanged, the check empties the tables the
    revision created or changed, and those whose keys point at them, and tries once more; when a foreign key keeps
    the rows from being removed, it empties them straight after the first refusal (D27). Once the downgrade
    succeeds, the walk goes on, and the report counts the refusals.
22. A downgrade that raises after changing the schema or the rows (a change committed outside the revision's
    transaction) fails with step `downgrade`, saying what changed before it refused.
23. A downgrade that still raises on emptied tables fails with step `downgrade` and its error. A revision whose module
    defines no module-level `downgrade` function fails step `downgrade` saying so, before any attempt, unless it is
    listed in `suite_migration_forward_only`. A `downgrade` whose body does nothing is legal for a revision that
    changes no schema (requirement 16), and fails as in 17 for one that does.
24. After each upgrade, every table the revision created or changed, and every empty table, gets one row. Changed
    means any column, constraint, index or trigger differs.
    - Tables are filled in the order foreign keys point. A nullable self-referencing key is left NULL. A fill is one
      transaction with deferred constraints (Contract, "Fill and cleanup transactions"), so a non-null
      self-reference or a cycle of non-null keys is filled when its keys are deferrable and the hook's rows close
      the cycle. Otherwise it fails step `rows` naming the tables of the cycle.
    - Each inserted row is recorded by its table's primary key (or replica identity index), as the insert returns
      it, so a row the product's own triggers rewrite afterwards is still found. A table with neither is recorded
      by the relation that holds the row and its `ctid` (`RETURNING tableoid, ctid`), so a row put in through a
      partitioned parent is found again in its partition (D25).
    - An insert that returns no row (a trigger or rule on the table kept the row out or put it elsewhere) fails
      step `rows` naming the table (D26).
    - Every column gets a value except identity columns, generated columns and columns whose default draws from a
      sequence.
    - Values cover integers, numeric, text, varchar(n), boolean, date, timestamp with and without zone, time,
      interval, uuid, json, jsonb, bytea, inet, enum and arrays. All but booleans, enums and foreign keys not
      under a unique constraint are unique across the walk (Contract, "Keys and their scope").
    - A unique foreign key (one-to-one) gets a referenced row nothing points to yet, added to the referenced table
      when there is none, so a table refilled after a later revision changes it passes without a hook.
    - A partitioned table is filled through its parent.
    - The version table, wherever `env.py` puts it and whatever it calls it, gets none.
    - A chain using all of these passes without a hook.
25. A table the generator cannot fill and the hook does not cover fails with the revision, step `rows`, the table and
    the database's error. The planted case is a check constraint the generated value breaks.
26. `pytest_suite_migration_rows(revision, table, serial)` is asked for every table before the generator. The rows it
    returns fill the table and override the generated values of the columns they name. With the hook, the table of
    25 passes, also when a later revision changes it and the table is filled again.
27. An empty list from the hook, or rows the database refuses, fail with step `rows`, naming the table. A row refused
    only at the commit, by a deferred key, names the table the error names, not the last table of the fill.

Models

28. After applying every revision, `models_match` passes when `alembic check` finds no difference. It fails with step
    `comparison` and Alembic's list when a model has a column no migration adds. Objects `env.py` excludes through
    `include_object` are not compared.
29. With `suite_migration_compare = false`, `models_match` is not collected and the report prints a deviation. With
    the setting on and an `env.py` that gives no target metadata, `models_match` fails, saying to give `env.py` a
    `target_metadata` or to set `suite_migration_compare = false`.

Messages, the runner, time

30. A product whose `env.py` prints to standard output, and logs more than 64 KB per command, passes; its output
    neither breaks the check nor stalls it.
31. A failure shows the step and the error, with no traceback of the package. A failure of a revision also shows
    its id and file, lists the revisions after it that were not checked, and, when the walk emptied tables earlier,
    which tables at which revision. A failure of no revision (`setup` before the chain is read, `one_head`,
    `comparison`) shows the configuration file instead, and `one_head` and `comparison` name the heads. Steps are
    `setup`, `upgrade`, `rows`, `downgrade`, `re-upgrade` and `comparison`. A cleanup after a refusal that fails, finds a
    row it put in still there after deleting it, or finds a row of a table without a key not where the fill left
    it, fails `downgrade` saying so; a keyed row already gone is counted and reported, not a failure (D25). When
    a foreign key keeps the fill's rows from being removed one by one, the first stage is skipped for the second,
    and the text names that key (D27).
32. The budget of `stairway` and of `models_match` is the `migration` budget times the number of revisions, times
    `SUITE_BUDGET_FACTOR`. When the time since the run started plus the hard limit would exceed
    `suite_database_stale_hours`, `setup` fails naming that setting. The report prints one line per run with the
    number of revisions walked out of the chain's, the stairway's time, and the slowest revision with its time; it
    is printed whenever the walk started, whether it passed or failed, and covers the revisions finished. A
    revision's time is its whole turn of the walk: upgrade, fill, every downgrade attempt with its cleanup,
    re-upgrade and refill. Deviations (20, 34) recorded before a failure are printed too.
33. A stairway interrupted by its hard limit fails naming the revision and the step in progress and the times of the
    revisions done so far, and the runner is ended. The report prints the summary line of 32 for the revisions
    finished and the deviations recorded before the interruption.

Several processes, released history

34. A revision listed in `suite_migration_forward_only` is upgraded with rows present and filled, and not undone
    or upgraded again. The report prints a deviation naming it. The stairway fails at step `setup` for a listed id
    that is not a revision of the chain, for an id listed twice, and for a list not closed downward (a listed
    revision coming down from an unlisted one), so the list can hold only the oldest part of the history.
35. Under xdist (`-n 2`), the check passes on a correct chain and leaves no database behind. The report prints each
    of the check's lines exactly once, the deviations of 20 and 34 included.
36. The setup follows the sequence in Contract: what fails step 3 fails even without a test database, and only then
    does a missing test database skip.

## NFRs

- Security: the runner's environment is the one the setup sequence gives (13a). The check creates and drops only databases it named, on a server
  already accepted as the checkout's stack (9, 10). A migration that connects elsewhere is stopped before it runs
  (13).
- Migrations and their reversibility: the task adds no migrations of its own; it is the check of them.
- Accessibility: not applicable, no UI.
- Rollback path: a product removes `suite_migration_check`, or pins `0.6.x`; waived as a test, it is configuration.
- Time: 32, 33; a chain is walked in one runner process.
- Compatibility: products that do not turn it on see at most the report line of 1 (criterion 1). Python 3.12 and
  3.13; Alembic from 1.19, as far as CI ran it: every criterion runs on both Pythons with the locked Alembic, and once
  more with the newest Alembic release (`.github/workflows/ci.yml`, one more job). A missing step API fails `setup`
  with the version (Contract).

## Assumptions made

| Decision | Rests on | Why |
|---|---|---|
| `check` runs in the runner through `env.py` and the autogenerate API with the guard first, not through `command.check` | the guard of `apply` and `undo` | The comparison reads the connection the guard proved |
| Deviation and summary lines travel as one list-valued property each | `plugin.Aggregator` keys `user_properties` by name | A repeated name would keep only the last line |
| Cleanup is in the item's teardown only, closing what was started and dropping what was created, each at most once | pytest's `SetupState` registers a node's teardown before its setup; the no-leftovers rule (criterion 9) | One place cleans up, after a failed or skipped setup too |
| The runner is started as `python -m suite_policy.alembic_runner <config path>`, with the working directory at the rootdir, the environment of setup step 2, and the check's URL in `SUITE_POLICY_MIGRATION_URL` (absent without a database); it builds `Config` from these before reading any command | the setup sequence in Contract; `subprocess` | The child has its configuration before the first command, and no product variable carries it |
| The version table is left out of holdings, contents, fills and cleanups; its rows are compared only in the schema snapshot | Alembic writes it on every step | An undo changes it by design; the schema comparison already holds it |
| Data-only revisions, and downgrades that delete or rewrite rows without dropping a table or column, are not held (requirement 13) | whether rows should be removed, kept or restored depends on what they mean to the product | The check holds what it can decide from the catalogue: schema and dropped data |
| The check is three tests collected from the configuration file, added to a run without arguments by each process itself | pytest's `config.args` and `pytest_collect_file`; under xdist each worker parses the invocation's arguments again | `-m`, `-k` and paths select it like any test; a run of one file does not pay for the chain |
| One test for the whole stairway, not one per revision | the steps depend on each other's state | Per-revision tests would each replay the chain, and xdist would split them |
| The budget is the `migration` budget times the revisions, for `stairway` and `models_match`, set when the test starts | `hang.py:77` reads the limit from the item's properties at each phase; `plugin.py:386` reads it from the call report | Both walk the whole chain; nothing new to configure |
| A fresh database per test, never the kept template | `database.create_own_database` | It starts from empty |
| Rows go into tables the revision created or changed and into every empty table, and stay for the next revisions | the rule (Task and why) | An upgrade runs with data in every table it touches |
| Every column gets a value except identity, generated and sequence-defaulted columns | a sequence must advance for the product's own inserts | A dropped column is seen to have held data, and a serial key's later inserts do not collide |
| What a table or column the revision created holds right after its upgrade is the revision's own to remove | the rule speaks of data the previous release cannot read; every created table and column still gets a row or value from the check, which counts | A seeded lookup table's downgrade can refuse only while rows beyond its seeds exist. Limit: data the upgrade moved in from objects it dropped also counts as its own; a downgrade that refuses on the check's row yet drops moved data without copying it back is not seen (README) |
| Any exception from a downgrade is a refusal if nothing changed and it passes once the rows are gone | Alembic has no refusal type | A refusal is told from a broken downgrade by behaviour, not wording |
| After a refusal: first only the rows of the last fill, then the revision's tables and those pointing at them | nothing runs between the fill and the downgrade but a downgrade proven to have changed nothing; the product's own triggers may have rewritten or deleted the fill's rows, which their key still finds or shows gone (D25) | The first stage keeps rows earlier revisions seeded. The second loses them: the walk refills empty tables (Approach step 5), so later revisions run with rows, but not with the earlier revisions' data, and a later failure names what was emptied (31). When a foreign key keeps the first stage from removing the rows (D27), the second comes after a single refusal, and a referencing table of an earlier revision loses its rows then |
| Each downgrade attempt is judged against reads taken immediately before it | Read order (Contract) | A cleanup does not make the next attempt look destructive |
| The deliberate marker is a module-level string constant read by `ast` | a constant or a docstring line were the two candidates, readable without importing | The reason reaches the report; a docstring line could match by accident |
| A downgrade that copies data back before dropping is declared with the marker; its reason says so | the check sees what is dropped, not where the data went | Telling copied data from lost data would need the product's meaning |
| Comparison through `alembic check` and `suite_migration_compare`, not a metadata import path | `env.py` already names the target metadata and the comparison options | Same differences as the product's own autogenerate |
| An empty chain fails `one_head` | a check over a set states that the set is not empty | Turned on and checking nothing is not green |
| An unreadable chain fails the three tests at `setup`, not the whole run | the chain is read in the runner when a test starts | The rest of the suite still reports |
| Forward-only revisions are listed in settings, never marked in their files | merged migrations are not edited | A product with history can turn the check on; each listed revision stays visible |
| The runner gets `-c lock_timeout=…` appended to `PGOPTIONS` | `transactions.py:56`, README "A lock timeout" | A downgrade waiting on a lock fails with the table instead of hanging |
| The runner's working directory is the rootdir | `plugin.py:249` (the migration command runs there) | Relative paths in the ini resolve as on the command line |
| The off-line of the report appears only when the configuration file exists | README "The report": the report prints what the configuration declares | A product on another migration tool is not told about Alembic forever |
| With `suite_migrate = none`, or a configuration file under a kind's directory: no special handling | `kinds.py` and the required-kind rule apply to these tests like to any other | One rule set for every test |
| Multi-database Alembic setups and `depends_on` across chains are out of scope; `depends_on` inside one chain orders the walk as Alembic orders it (dependencies first), counts toward the forward-only closure, and stays applied when the dependent revision is undone | one chain, one database; Alembic's revision map | A revision's dependencies are part of the state it started from |
| The extra's Alembic floor is 1.19, with no upper bound | the step API was tried on 1.19; CI runs the locked and the newest release | An upper bound in a public plugin blocks products' upgrades; a missing API fails `setup` loudly instead |
| A product that leaves `migration` out of `suite_required_kinds` gets a deviation, not a refusal | `kinds.py` lets the product choose its required kinds | The choice stays the product's, and it is visible |
| Forward-only revisions may only be the oldest part of the history | merged migrations are not edited; new ones must have downgrades | A new revision cannot escape the rule through the list |
| The stale cleanup's age rule also covers the check's databases, and a walk that could outlive it is refused | `database.drop_stale_databases` ages by the run stamp | No lease is needed: a walk cannot run past its hard limit |
| The runner overrides `sqlalchemy.url` in Alembic's `Config`, not through the environment | Alembic reads that option from its `Config` | The default `env.py` of `alembic init` reads it |
| `models_match` runs whatever `one_head` finds | the three tests are independent; Alembic applies every head | One failure does not hide another |
| `suite_migration_compare = false` removes `models_match` and prints a deviation | a skipped required-kind test fails CI; a test that checks nothing must not pass | The choice is visible, and nothing is green on nothing |
| A failure in removing rows after a refusal fails `downgrade`; a keyed row already gone is not a failure, a row of a table without a key that is not where the fill left it is (D25) | Read order (Contract): the next attempt is judged on reads that assume the cleanup happened | A cleanup that silently missed leaves the next attempt judged on the wrong rows; a keyed row that is gone cannot be judged on |

## Approach

The stairway, for each revision `r` in the order Alembic applies the chain (base first, every revision after the
revisions it comes down from), with `S` the applied revisions before it:

1. read the schema `P`; `apply [r]` — an error fails `upgrade`;
2. read the schema `A` and the holdings `H0`; fill the tables `r` created or changed and every empty table (hook
   first). `CannotFill` fails `rows`. A forward-only `r` ends here, and the walk goes on to the next revision with
   these rows in place; otherwise:
3. for attempt k = 1, 2, 3, read the schema `Xk`, holdings `Hk` and contents `Ck`, then `undo r`:
   - it raises: read again; a schema or contents different from `Xk`/`Ck` fails `downgrade`, saying it changed them
     before refusing. Otherwise k = 1 deletes the rows of step 2's fill, k = 2 empties `r`'s tables (with those
     pointing at them), and k = 3 fails `downgrade`;
   - it succeeds: read the schema `D` and the holdings `Hd`. `D ≠ P` fails `downgrade` with the differing lines.
     `lost_data(P, Xk, D, Hk, H0, Hd)`
     not empty fails `downgrade`, unless `r` declares the drop, which records a deviation. Both are reported when
     both hold;
4. `apply [r]` again — an error fails `re-upgrade`; read `B`; `B ≠ A` fails `re-upgrade`;
5. fill the empty tables again, so that the next upgrade runs with rows everywhere.

`models_match` applies every revision in the same order in a fresh database, then runs `check`.

Rejected options:

- in-process Alembic: cached settings point at the wrong database;
- a subprocess per command: three process starts per revision;
- `alembic downgrade <rev>@-1`: ambiguous at merges;
- a separate metadata import path: its differences would be unlike the product's own autogenerate;
- one test per revision: it replays the chain and splits across xdist workers.

## Decided during implementation

| # | Fork | Chosen | Why | Alternative | How to undo | Kind | Verdict |
|---|---|---|---|---|---|---|---|
| D1 | How a refused configuration ends the run | `pytest.UsageError` from `pytest_configure`: exit code 4 (`USAGE_ERROR`), the message on standard error, no test runs | pytest's own way to say the command line or configuration is wrong; a CI log shows it first | a collection error per test, exit code 2 | raise a collection error from `MigrationChainFile.collect` instead | technical || accepted |
| D2 | The text of a failure | `step <step>, revision <id> (<file>):` or `step <step>, <config file>[, heads …]:`, then the error on the next line, rendered with `pytrace=False` | the step, the revision and the file come first, as criterion 7 asks; no traceback of the package | a traceback ending in the package's code | change `_CheckItem.fail` | technical || accepted |
| D3 | Where Alembic's missing step API surfaces | the runner answers every command with the error naming the installed version and 1.19, so the first command — reading the chain — fails step `setup` | the chain is read in setup, so the failure lands where Contract places it | a check in `pytest_configure` that imports Alembic in the test process | move the check to `pytest_configure` | technical || accepted |
| D4 | How the test process knows it has read everything the runner printed before an answer | the runner writes a marker line to standard error right before each answer; the error of a failed command carries the last lines up to that marker | without it the tail added to an error could be cut short by thread timing | read standard error with a fixed delay | drop the marker and the wait in `_Tail` | technical || accepted |
| D5 | A hang in `models_match` | `runtest` lets the hang guard's interruption end the call quietly, so the report shows the guard's message naming the test and the limit, not a traceback through the runner | the hang message is the one that says what to do | the default traceback through `alembic_runner` | remove the `except hang.TestHung` in `ModelsMatch.runtest` | technical || accepted |
| D6 | The text for two heads and for an empty chain | names the heads and the configuration file and says to join them with a merge revision (`alembic merge heads`); an empty chain says there is nothing to check | the fix is the command a developer runs next | the bare count | change `OneHead.runtest` | technical || accepted |
| D7 | What the newest-Alembic CI job runs | the tests of the migration check only, on Python 3.13, after `uv pip install --upgrade alembic` past the lock | only these tests reach Alembic; the rest of the suite does not change with its version | the whole suite once more | widen the job's `pytest` line | technical || accepted |
| D8 | What the README says about an async `env.py` | "has not been tried" under "What it does not do yet"; no async variant in the tests | an async `env.py` is not among the variants the tests build; a claim of support would be untested | claim support | add a test with an async `env.py` and drop the line | technical || accepted |
| D9 | `one_head`'s runner environment in a run with a test database | the database variables and `SUITE_POLICY_MIGRATION_URL` name `<base>_<run>_<process>_mig0`, a database never created; removed without a test database | revision modules may import product code that reads the URL at import; removing the variables made a readable chain unreadable, while pointing them at the process's database would let a stray connection reach it | remove them (the plan's first text) | pass `None` as the runner's database for `one_head` | technical || accepted |
| D10 | Alembic configuration kept in `pyproject.toml` (`[tool.alembic]`) | not read; listed under "What it does not do yet" | the check reads the file `suite_alembic_config` names, an ini file, as criterion 3 describes; reading `pyproject.toml` too is new behaviour with its own tests | build `Config` with `toml_file` as well | add `toml_file` in `alembic_chain.alembic_config` and its tests | technical || accepted |
| D11 | A run that starts in a subfolder of the rootdir | does not collect the check, like a run naming that subfolder | criterion 2 defines a run without arguments as one from `testpaths` or from the rootdir | collect it in every run that names no paths | drop the `INVOCATION_DIR` condition in `_add_to_a_run_without_arguments` | technical || accepted |
| D12 | Which Alembic versions CI runs | the locked one with the whole suite, 1.19 and the newest release with the check's tests | the README states 1.19 as the oldest supported version; only a version CI ran is supported | state "tried on 1.19" | drop the `1.19` leg and reword the README | technical || accepted |
| D13 | The schema `P` of the first revision | the walk first runs `env.py` with no step (`apply []`), so Alembic creates its version table, and `env.py` whatever it creates on every run, before `P` is read; the first reply also names the version table | otherwise the first revision's downgrade leaves an empty version table (and, say, the schema `env.py` creates for it) that the empty database before it did not have, and every chain would fail `downgrade` at its first revision | read `P` of an empty database and leave the version table out of the comparison | remove the first `apply` in `_Walk.run` | technical || accepted |
| D14 | A table or column renamed, and whether the revision created one | identity decides both: an object is lost when its identity (`oid`, `oid.attnum`) is in none of the objects after the downgrade, whatever its name; the revision created an object when its identity is not among those read before its upgrade. A table built anew under its old name is therefore filled, and emptied in the second cleanup stage, like one created under a new name; a renamed table or column that existed before counts everything it held. Known consequence: a table rebuilt in the upgrade and rebuilt back in the downgrade counts as dropped and created again, so the check's row in it is reported lost even when every row was copied back; such a revision declares `DESTRUCTIVE_DOWNGRADE` | a rename keeps the rows; one definition of "created" for the fill, the emptying and the loss count — with the name used in one place and the identity in another, a rebuilt table got no row from the check and a downgrade dropping it passed silently | judge by name; or "existed if its identity or its name was there", which also fails the rebuild-back case | compare by name in `schema_snapshot._created` and drop `_renewed` in the walk | technical || accepted |
| D15 | The range of generated numbers | `integer` and `bigint` values from 1,000,000 up, `smallint` from 10,000 and wrapping round below its limit instead of overflowing, a `numeric` too narrow for that the counter itself; bounded text the last base-36 digits that fit | products seed lookup tables with small explicit keys (1, 2, …), which small generated keys would collide with | start every number at 1 | change `row_generator._generated` | technical || accepted |
| D16 | A key that may not be null, pointing at an empty table | a row is first put into the referenced table in the same fill (the plan says so for one-to-one keys only); a cycle of such keys fails `rows` naming its tables | the fill does not depend on the order the tables were listed in | fail `rows` for the referencing table | restrict `_key_values` to one-to-one keys | technical || accepted |
| D17 | Two `DESTRUCTIVE_DOWNGRADE` assignments in one revision | the chain is unreadable, so every collected test of the check fails `setup` naming the file, not only `stairway` | the marker is read with the chain, in the runner, once | carry the error in the chain for `stairway` alone | add a per-revision error to the chain reply | technical || accepted |
| D18 | What the hook may get wrong besides an empty list | a hook that raises, gives a row that is not a mapping, or names a column the table does not have fails `rows` naming the table; a mapping value is sent as `jsonb`; the hang guard's interruption inside the hook passes through to D20; an answer that is not a list of rows (a number, say) fails `rows` naming the table as well (amended after review) | each is a product error that should read like 27, not like a traceback through the package | let the exception through | change `RowGenerator._ask` and `_fill_table` | technical || accepted |
| D19 | The summary line and the refusal count | `stairway: N of M revisions walked in T s, K refusals; slowest revision R T s`; a refusal is one refused attempt, so a revision refusing twice counts two; the failure after the last attempt says what each cleanup actually did, including that there was nothing to remove or empty | the line answers "how far, how long, where the time went"; counting attempts shows how much retrying the walk did | count revisions that refused | change `_Walk.summary` and `_Walk.refusals` | technical || accepted |
| D20 | A stairway interrupted by its hard limit | the test fails with its own message (step and revision in progress, the times of the revisions finished, the revisions not checked) followed by the hang guard's message | criterion 33 asks for the revision, the step and the times, which the guard's message alone cannot give | the guard's message alone, as in `models_match` (D5) | let `TestHung` through in `Stairway.runtest` | technical || accepted |
| D21 | Partitions and inheriting tables in holdings | every physical table — plain, partitioned, partition, inheriting — is held alike: its identity, its columns' identities, the rows that lie in it (`count(*) from only`) and the non-null values that lie in it; a gone table is charged with its own rows, a gone column with its own values. A partitioned table holds none of its own, so dropping it, or a column of it, names each partition with its count; a partition detached and kept, or attached back, loses nothing | criterion 19 is about data the downgrade dropped, and a partition is a table. Holding partitions through their parent charged the parent with its descendants (a detached partition read as lost), and holding partitions without their columns made a partition attached back read as dropping its columns; one rule for every physical table needs no special case | hold partitioned tables through their parent | change `read_holdings` and `_TABLES_WITH_COLUMNS` | technical || accepted |
| D22 | Columns the database fills | a stored generated column is not held, so dropping one is no loss; identity columns and columns drawing from a sequence are held as before | a generated value is computed again from the row; an identity value may be what other rows point at, so dropping it does lose data | hold every column; or leave identity columns out too | change the column filter in `_TABLES_WITH_COLUMNS` | technical || accepted |
| D23 | The version table when `env.py` names no schema | the schema the runner's search path finds Alembic's table in, as Alembic's unqualified name does; `current_schema()` only while the table does not exist | a revision that creates a schema earlier in the search path changes `current_schema()` but not where Alembic keeps its table | `current_schema()` alone | revert `_version_table` in `alembic_runner` | technical || accepted |
| D24 | Reading the marker from a revision's source | in the encoding the source declares (PEP 263); a revision shipped without source declares it as the module's attribute | 0.7.0 read every chain the import system reads; the marker must not make one unreadable | UTF-8 only, no sourceless revisions | change `alembic_chain._declared` | technical || accepted |
| D25 | How the check finds its own rows again after a refused downgrade | by the table's primary key, or its replica identity index, as the insert returned it; `ctid` only for a table with neither. A keyed row the delete no longer finds is already gone — the product's own trigger or key removed it — and is not a failure; the attempt-3 text says how many were gone. A keyed row the delete did not remove yet still there (a trigger or rule swallowed the delete) fails `downgrade` (`RowsKept`). A row of a keyless table not at its `ctid` still fails `downgrade` (`RowsMoved`): a row the product deleted cannot be told from one it rewrote, and the check removes no row on a guess. A table whose triggers forbid deleting its rows fails the cleanup with the database's error; getting past such a trigger needs the table owner's rights, which the check does not take (README limit) | a counter cache or audit trigger rewrites the fill's rows (a parent's count), moving their `ctid`; a correct chain whose downgrade refuses on the check's rows then failed with `RowsMoved` | `ctid` for every table, with the limit in the README | record rows by `ctid` alone in `_insert` and `delete_inserted` | technical || accepted |
| D26 | An insert that returns no row | step `rows` fails naming the table: a trigger or rule kept the row out or put it elsewhere, so the check could not find it again to remove it | a trigger-routed inheritance table returns no row; the walk ended in an assertion through the package | skip the table | let `_insert` return nothing | technical || accepted |
| D27 | The first cleanup stage blocked by a foreign key | when removing the fill's rows one by one fails on a foreign key — typically an audit, history, outbox or notification row a trigger of the product added, pointing at them through a key that does not cascade, or a back pointer a trigger keeps from one fill row to another through a key that is not deferrable — the check goes straight to the second stage (emptying the revision's tables and those pointing at them) instead of failing; the attempt text says the rows were left in place and names the key the database reported, never a cause it did not observe; the failure text of every stage is derived from the attempts actually made (amended after review) | such trigger-added rows are as common in real schemas as the triggers D25 covers; the second stage already exists, and `TRUNCATE` fires no row triggers | a README limit; or also deleting the rows that point at the fill's rows | fail `downgrade` on the foreign key error in `_Walk._remove` | technical || accepted |

## Out of scope

- Node products.
- Linting migrations for dangerous operations; rehearsals on a copy of production data.
- Wiring the check into any product.
- Downgrades that delete or rewrite rows without dropping a table or column (requirement 13).
- Multi-database Alembic setups.
- Starting the walk from a baseline revision for speed (only if a real chain proves too slow).

## Size

37 criteria (1–36 and 13a) × 36k ≈ 1.3 million output tokens (±30%), about two to three limit windows, split as
in Parts: part 1 holds about 21 criteria, most of them in part, ≈ 0.5 million; part 2 about 22, with the
stairway's walk and generator, ≈ 0.8 million.
