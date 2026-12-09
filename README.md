# pytest-suite-policy

A pytest plugin that holds a test methodology instead of describing it. Installing it is enough: it loads
through pytest's entry points, every rule is on by default, and a test or a configuration that breaks a rule
fails the run with a message that names the rule's section below.

The rules come from one observation: a testing rule that lives only in prose drifts away within months. So each
rule here is checked by the plugin, and each check has a planted violation in the package's own tests — a small
suite that breaks the rule and must fail.

The database rules assume PostgreSQL, and the transaction fixtures assume SQLAlchemy 2. Everything that does not
touch a database works without either.

## Contents

- [Installing](#installing)
- [The rules](#the-rules)
  - [Kinds of tests](#kinds-of-tests)
  - [The database](#the-database)
  - [Reference data and footprints](#reference-data-and-footprints)
  - [Providers and the network](#providers-and-the-network)
  - [The process around a test](#the-process-around-a-test)
  - [Skips and retries](#skips-and-retries)
  - [Time budgets and hangs](#time-budgets-and-hangs)
  - [The checkout's own stack](#the-checkouts-own-stack)
  - [The migration check](#the-migration-check)
- [Affected tests](#affected-tests)
- [The report](#the-report)
- [Settings](#settings)
- [Fixtures](#fixtures)
- [Hooks](#hooks)
- [Recordings](#recordings)
- [What it does not do yet](#what-it-does-not-do-yet)
- [Developing the package](#developing-the-package)
- [License](#license)

## Installing

```toml
[dependency-groups]
dev = ["pytest-suite-policy[sqlalchemy]>=0.9,<0.10"]

[tool.pytest.ini_options]
strict = true
suite_migrate = "alembic upgrade head"
suite_migration_sources = ["migrations", "alembic.ini"]
suite_env_prefixes = ["MYAPP_"]
```

The `postgres` extra brings psycopg 3, enough for a database per process; `sqlalchemy` adds SQLAlchemy 2 for the
transaction fixtures; `alembic` adds Alembic for [the migration check](#the-migration-check). To use a version that is not on PyPI yet, pin a tag of this repository:

```toml
dev = ["pytest-suite-policy[sqlalchemy] @ git+https://github.com/brus-vl/pytest-suite-policy@v0.9.0"]
```

It needs Python 3.12 or later and pytest 9 or later. The hard limit on hanging tests needs `SIGALRM`, so it is
off on Windows, and the report says so.

## The rules

Each section says what a rule is for and what fails when it is broken. The settings named here are described in
full under [Settings](#settings).

### Kinds of tests

A test checks behaviour on the narrowest kind that can still tell the truth about it. Fakes are for
orchestration; the real database is for the truth about persistence; real parts together only for behaviour that
exists where they meet. There are seven kinds:

| Kind | What it checks | What it may touch |
|---|---|---|
| `unit` | domain rules: entities, values, calculations | code only |
| `application` | a use case: branching, order of steps, retries, through fakes of its ports | fakes; no database, no app |
| `database` | queries, constraints, mapping, repositories | the real database, in a transaction rolled back after the test |
| `contract` | a boundary: an HTTP route, a message handler, a provider's answers decoded from recordings | the app with fakes behind it; no database |
| `migration` | one schema or data transition | the real database, raised to the revision under test |
| `integration` | behaviour that exists only across several real parts | the database with real commits, the whole app |
| `e2e` | a person's task through the interface | a disposable stack |

- **One kind per test.** A test with no kind marker, or with two, errors at setup. The marker
  (`@pytest.mark.unit`, `@pytest.mark.database`, …) goes on the test, the class or the module. A test of no kind
  is a test nobody decided how to run.
- **A kind touches only what it may.** A `unit` or `application` test that requests a database or app fixture,
  directly or through other fixtures, errors at setup; so does a `contract` test that reaches a database fixture,
  and a `database` test that reaches a committing fixture. A fast test that quietly reaches the database is no
  longer fast, and a rolled-back test that commits leaves state behind for the next one.
- **The directory agrees with the marker.** A test under `tests/unit/` (the outermost directory named after a
  kind) marked anything but `unit` errors at setup. The marker survives a moved file; the directory catches a
  marker copied by mistake.

Markers that say who wrote a test rather than what it checks — `acceptance` by default — may stand next to the
kind.

### The database

Every process gets a database of its own, built from the product's migrations, and a test cleans up by rolling
back rather than by truncating.

- **A database per process and per run.** With `TEST_DATABASE_URL` set, every process (each xdist worker, or the
  single process of a run without workers) creates its own database before collection, points
  `TEST_DATABASE_URL` and `DATABASE_URL` at it, and drops it at the end. Two processes on one database produce
  failures that cannot be told apart from a regression. The name carries the run and the process and fits
  PostgreSQL's 63-byte limit without being cut; databases left by killed runs are dropped by age, and nothing is
  dropped that the plugin did not name.
- **The locale is probed.** The database is created with the encoding and locale of the base database, and one
  that lower-cases non-Latin letters differently from Python refuses the run: in a `C` locale `lower()` leaves
  them alone, and case-insensitive unique indexes then pass tests without catching duplicates.
- **The schema comes from the migrations.** With a test database, the run refuses to start without
  `suite_migrate`. The command runs once into a template database, and every process's database is a copy of it
  (`CREATE DATABASE … TEMPLATE`). A schema built from ORM table definitions lacks what production has: triggers,
  functions, data migrations. A failing command refuses the run with its output. A product with no migrations
  writes `suite_migrate = none`, and the report prints that as a deviation.
- **The migrated template is kept between runs.** With `suite_migration_sources` naming everything the migration
  command reads, the template is kept and built again only when those files, the command, the server's version or
  the base's locale change. A kept template accepts no connections, and it gets its name only after the
  migrations succeeded. A listed source that does not exist refuses the run; `--suite-fresh-template` builds the
  template again on request.
- **Rolled back by default.** `suite_connection` and `suite_session` run the test inside a transaction that is
  rolled back afterwards; a `commit()` in the code under test becomes a savepoint. The rollback is the cleanup,
  so nothing is truncated or reseeded.
- **Real commits only where asked.** `suite_committed_database_url` and `suite_committed_engine` commit for real
  and copy the template back over the process's database after the test. They are for what only a commit shows:
  two sessions competing for a row, deferred constraints, anything delivered after a commit. Without
  `suite_migrate` they error.
- **A lock timeout.** The package's connections carry `lock_timeout` (5 s by default), so a transaction left open
  fails the next test with a named table instead of hanging the run.
- **A race waits for the database, not for time.** `suite_until_blocked()` returns once a session waits on a lock
  another session holds, and fails the test when none does within its limit. A `sleep` between two sessions
  catches the defect only when the schedule happens to be lucky.
- **A server of its own for server-wide state.** Transaction ids, snapshots, locks and `pg_stat_activity` are
  shared by every database on a server, so a test that reads them on a shared server waits for other people's
  work. `suite_own_server_url` starts a throwaway cluster for such tests.

### Reference data and footprints

Migrations often carry reference data: currencies, rates, catalogues. Tests may use it; what breaks suites is
assuming what else is in the table. A test asserts about its own rows, found by key, never about the whole table;
it never creates a row that reference data owns; and it never deletes or rewrites reference data to get a clean
table.

- **The noisy run.** With `--suite-noise`, the product's `pytest_suite_reference_noise` hook adds plausible extra
  rows to every reference table of the template. A test that counts or ranks across a whole table fails in this
  run instead of on the day real reference data arrives. The noisy run refuses to start without the hook.
- **Reference data is unchanged after every test.** In the noisy run the plugin photographs the reference rows
  and checks after each test, before the rollback, that every one is still there unchanged. A test that deleted
  or rewrote one errors at teardown; a row the test added under its own key passes.
- **A command states its whole footprint** (a trial). Finding your own row by key does not see a stray row the
  code wrote into another table. `suite_footprint` counts and checksums the rows of every table before and after
  the action, and `change.assert_only(gained=…, lost=…, changed=…)` fails when anything else changed.
- **A refusal changes nothing.** `change.assert_nothing_changed()` fails a forbidden attempt that wrote anything,
  naming the tables: a refusal that answered 403 and wrote anyway is a leak no positive test sees.

The footprint check is a trial because it costs a query per action. Its time is a line of the report, with its
share of the run's test time, and above 5% the report warns that it costs more than it gives.

### Providers and the network

- **Providers answer from recordings.** `suite_recorded_server` serves recordings of a provider's real answers
  from a small HTTP server on loopback, one per test, so the code goes through its real HTTP client, timeouts and
  headers. A recording without a passport — when it was taken, from which API version, by which request — does
  not load, and a call no recording answers fails the test even when the code swallowed the error.
- **A recording says what it hid.** Recordings are committed, so personal data and secrets are replaced with
  `REDACTED` first. `passport.redacted` lists every replaced field; a recording whose list is absent, names a
  field the answer lacks or that still holds a value, or leaves a `REDACTED` unlisted does not load. A field
  deleted instead of replaced would later read as one the provider may leave out.
- **No network.** Every outbound connection except loopback, Unix sockets, the database hosts and the hosts in
  `suite_network_allow_hosts` raises `OutboundConnectionRefused`. It is not an `OSError`, so production code
  that catches network errors cannot swallow it.
- **The stand's channels are local.** The network gate covers the test process only. A test that drives a second
  process — an engine, a worker — does not see where that process sends mail, push messages or texts. The
  product's `pytest_suite_outbound_channels()` hook names them, and the run refuses to start when one is not
  loopback, a Unix socket, a database host or a listed host.

### The process around a test

The process a test runs in is a dependency like the database, and it must be the same on every machine.

- **The product's environment is removed.** A test that reads the developer's variables or `.env` talks to their
  database and passes on one machine only. Before the product's `conftest.py` is imported, every variable
  starting with one of `suite_env_prefixes` is removed, so only what the suite sets itself is seen. The setting
  is required; a product that reads no environment of its own writes `none`, and the report prints it as a
  deviation. A prefix that would remove `PATH`, `HOME`, `LC_*`, `TZ` or the package's own variables is refused.
- **The clock zone and the locale are pinned.** The process, its subprocesses and libpq sessions (`PGTZ`) run in
  `suite_timezone` and `suite_locale`. The default zone, `Pacific/Chatham` (+12:45 or +13:45), is deliberately
  far from UTC and not a whole hour away, so code that assumes UTC, a whole-hour offset or one date for "today"
  fails in the suite rather than for a user. A zone or locale the machine lacks refuses the run instead of
  falling back to UTC.
- **State is reset after every test.** The product's `pytest_suite_reset_state()` hooks run after every teardown,
  failed tests included. Caches, rate limiters and singletons left behind fail a later test, and only when the
  order changes.
- **No real waiting in fast kinds.** `time.sleep` and `asyncio.sleep` with a pause above zero fail a `unit`,
  `application` or `contract` test, even when the code caught the refusal; such a test moves an injected clock
  instead. This catches what a linter cannot see, such as a retry library sleeping inside itself.
  `asyncio.sleep(0)` stays allowed.

### Skips and retries

- **Strictness.** The run refuses to start without `strict = true`, so an unknown marker fails and an `xfail`
  that passes fails the run.
- **No retries.** The run refuses to start with `pytest-rerunfailures` or `flaky` installed. A test that passes
  on the second attempt is a defect in the test or in the code.
- **No silent skips.** A skipped test of a required kind (`database`, `migration`, `integration` by default)
  fails the run in CI (`--suite-ci`, or the `CI` variable set to `true`) and is a warning elsewhere. "Not
  checked" is not "green".

### Time budgets and hangs

- **A budget per kind.** A test over its kind's budget fails the run unless it is marked
  `slow(max_seconds=..., reason=...)`, and then it fails over `max_seconds`. The defaults, in seconds:

  | unit | application | contract | database | migration | integration | e2e |
  |---|---|---|---|---|---|---|
  | 0.2 | 0.5 | 1 | 2 | 5 | 10 | 60 |

  `SUITE_BUDGET_FACTOR` in the environment multiplies every budget on a slower machine; it cannot be below 1.
- **A hang fails with its name.** A budget is checked after the test returns, so a test that never returns
  escapes it: the CI job is cut off by its own timeout and nothing says which test hung. Every phase — setup,
  call, teardown — runs under a hard limit, the budget times `suite_hang_factor`, at least 30 s. Past it the test
  is interrupted and fails, even when the code caught the interruption; code that keeps hanging is ended 15 s
  later by `faulthandler`, which prints every thread's stack. `pytest-timeout` refuses the run, since it arms the
  same signal.

### The checkout's own stack

Several people or agents may work on one product at once, each in a checkout of their own. A database server
installed on the machine keeps whatever runs leave on it, and a server shared by two checkouts lets them get in
each other's way. So tests run only against the database of the checkout's own Docker Compose stack.

With a test database, the run compares the server's `cluster_name` with the checkout's compose project
(`COMPOSE_PROJECT_NAME`, else the folder's name as Compose spells it). Only the server's own start can set
`cluster_name`, so a client cannot claim it. A server installed on the machine names no stack, and another
checkout's names another; both are refused before anything is created or dropped on them.

The product's compose file starts its test database like this:

```yaml
services:
  postgres:
    image: postgres:17
    command: [postgres, -c, "cluster_name=${COMPOSE_PROJECT_NAME}", -c, fsync=off]
    environment:
      POSTGRES_HOST_AUTH_METHOD: trust
    tmpfs:
      - /var/lib/postgresql/data
```

The stack should cost no speed: start it once and keep it up between runs; run the suite inside it, next to the
database, because under Docker Desktop a query through a published port is several times slower; keep the test
data in memory; and let the health check answer as soon as the server is ready. This repository's own
[`compose.yaml`](compose.yaml) is a complete example. `suite_stack_server = false` switches the check off while a
product's tests move to a stack, and the report says so.

### The migration check

A product's own migration tests usually check the revisions someone remembered to test. The migration check runs
the whole Alembic chain the way production runs it, through the product's own `env.py`, and needs no test code.
It is off by default; a product turns it on with the `alembic` extra and

```toml
[tool.pytest.ini_options]
suite_migration_check = "alembic"
suite_alembic_config = "alembic.ini"  # the default, relative to the rootdir
```

The Alembic configuration file is then collected as a test file holding three tests of the `migration` kind:

- **`one_head`** — the chain has exactly one head. Two heads mean two branches nobody merged, and
  `alembic upgrade head` refuses them on deploy. An empty chain fails too.
- **`stairway`** — from an empty database, every revision in the order Alembic applies it (bases first, every
  revision after the revisions it comes down from and those it names in `depends_on`) is walked in five steps:
  upgraded to with rows in the tables, filled, downgraded, upgraded to again, and the empty tables filled again so
  the next revision upgrades with rows everywhere. Described in detail below.
- **`models_match`** — every revision is applied, in order, to a fresh empty database, and Alembic's comparison of
  the product's `target_metadata` with that database finds nothing, as `alembic check` does. A model changed
  without a revision, or a revision that builds something the models do not hold, fails here.
  `suite_migration_compare = false` leaves this test out, for a product whose `env.py` has no `target_metadata`;
  the report prints that as a deviation.

A run without arguments (from `testpaths`, or from the rootdir when there are none) collects the file next to the
suite's own tests, under xdist too; `pytest alembic.ini` runs the check alone, and a run that names other paths, or
starts in a subfolder of the rootdir, does not collect it. A failure names its step — `setup`, `upgrade`, `rows`,
`downgrade`, `re-upgrade` or `comparison` — with the error Alembic or the database gave; a failure of a revision
names the revision and its file, and in the stairway also the revisions after it that were not checked and the
tables the walk emptied earlier. The package's own code is left out of it.

#### The stairway

For each revision, with `P` the schema before it:

1. **`upgrade`** — the revision is upgraded to with rows in every table. An upgrade that fails only because rows
   are present (a `NOT NULL` column without a default, say) fails here with the database's error.
2. **`rows`** — every table the revision created (a new name, or a table built anew under an old one) or changed
   (any column, constraint, index or trigger) and every
   empty table gets one row. Tables are filled in the order their foreign keys point, in one transaction with
   constraints deferred. Every column gets a value of its type — nullable ones too, so a dropped column is seen to
   have held data — except identity columns, generated columns and columns whose default draws from a sequence. A
   nullable key pointing at its own table is left NULL; a one-to-one key takes a referenced row nothing points at
   yet, and a new one is put into the referenced table when there is none. A partitioned table is filled through
   its parent; Alembic's version table, wherever `env.py` puts it, gets nothing. Values come from one counter, so
   they do not repeat in one walk while their type has room: booleans and enum values take the first value of
   their type, and times, narrow numbers, short strings, bit strings, network addresses and smallints wrap round,
   so a unique column of such a type gets its values from the hook. Each table is filled inside a savepoint of its
   own. A table that already holds rows — a singleton a revision seeds, say — or that the check's own cleanup
   emptied and no fill has given a row since, whose generated row the database refuses on the table's own unique,
   primary-key, check or exclusion constraint or unique index, is left as it was. So is a table with generated rows
   whose keys that may not be null need a new row in a table that takes none, when it holds rows in the same sense,
   or when the table it needs takes none only because the check's own cleanup emptied it (see the limits). The
   report names each table left, with the constraint, as a deviation. Any other
   refusal fails here, naming the table and the database's error; a cycle of keys that may not be null names the
   tables of the cycle. An insert that returns no row — a trigger or rule kept it out or put it
   elsewhere — fails here too, since the check could not find the row again.
3. **`downgrade`** — the revision alone is undone (a merge un-merges into its parents; what it names in
   `depends_on` stays applied). The schema after it must be `P` — schemas, extensions and their versions, tables
   and partitioning, columns with type, nullability, default, identity and generation, constraints, indexes, types,
   sequences, views, functions, triggers and the rows of the version table; column order, sequence positions,
   objects owned by an extension and system schemas are not compared. And it must not drop a table or column
   holding data the check put in: one that existed before the revision counts everything it held, one the revision
   created counts only what was added after its upgrade, so rows the revision seeded are its own to remove. Which
   is which is judged by the object's identity in the catalogue, not its name. Every table counts the rows and
   values that lie in it: a partitioned table holds none of its own, so dropping it, or a column of it, counts each
   partition with it, and a partition detached and kept, or attached back, lost nothing. A stored generated column
   holds nothing the check put in. A table or column dropped and created again counts as dropped; one renamed does
   not. A downgrade that raises,
   having changed neither the schema nor any row, is a **refusal**: the check removes the rows of its last fill —
   found by the table's primary key, so the product's own triggers may have rewritten them; rows they already
   removed are counted as gone — and tries again, then empties the revision's tables and the tables whose keys
   point at them, and tries once more. When a foreign key keeps the rows from being removed one by one (an audit
   row a trigger added that points at them, say), they are left in place and the check goes straight to emptying
   the tables.
   One that raises after changing something, or still raises on emptied tables, fails. A revision with no
   module-level `downgrade` function fails here before any attempt.
4. **`re-upgrade`** — the revision is upgraded to again, and the schema must equal the first upgrade's: a default
   computed when the upgrade ran fails here.
5. The empty tables are filled again.

A revision whose downgrade drops data on purpose declares it with a module-level string constant, read from the
file without importing it:

```python
DESTRUCTIVE_DOWNGRADE = "the audit trail before this revision is archived elsewhere"
```

The walk then passes the drop, and the report prints a deviation with the revision, what it dropped and the
reason, or says it dropped nothing. An empty string, or an assignment inside a function, a class or a condition,
declares nothing; two module-level assignments fail `setup`. A revision shipped without its source declares it as
the module's attribute.

Revisions released before downgrades were required are listed in `suite_migration_forward_only`: each is upgraded
with rows present and filled, never downgraded or upgraded again, and printed as a deviation. The list may hold
only the oldest part of the history: an id that is not a revision, an id listed twice, or a listed revision that
comes down from or depends on an unlisted one fails `setup`.

Where generated values do not fit — a check constraint, a format, a cycle of deferrable keys — the product gives
rows through the hook `pytest_suite_migration_rows` (see Hooks). The report prints one line per run with the number
of revisions walked out of the chain's, the time of the walk, the refusals and the slowest revision with its time,
also when the walk failed or was interrupted by its hard limit.

How it runs:

- **In a process of its own.** Reading the chain imports the revision modules, and they may import product code
  that reads a database URL at import. So Alembic runs only in a runner process started for the test, with the
  working directory at the rootdir. Its environment is the test process's, except that every set variable of
  `suite_database_env` and `SUITE_POLICY_MIGRATION_URL` name the check's database, `sqlalchemy.url` is set to the
  same URL, and `PGOPTIONS` gets `-c lock_timeout=<suite_lock_timeout>`. `one_head` needs no database: its runner
  gets a URL of a database that is never created, so product code that reads the variables at import can be
  imported and nothing can connect. Without a test database the variables are removed. The runner does not put the
  rootdir first on `sys.path`, so a product's own package named `alembic` does not shadow the library; the
  product's paths come from Alembic's `prepend_sys_path`, as on the command line.
- **In a database of its own.** `stairway` and `models_match` each create a database next to the source
  database, named like the process's own with `_mig1` and `_mig2` at the end, and drop it in teardown, whatever
  the outcome. The stale cleanup recognises them by the same age rule.
- **Every command proves where it landed.** Before the first migration step, and before the comparison, the
  runner asks the migration connection for `current_database()`. If it is not the check's database — say, the
  product's `conftest.py` copied the process's URL into a variable the package does not redirect — the test fails
  before any step runs there, naming both databases and the setting to list the variable in.
- **Under its own budget.** The budget of `stairway` and of `models_match` is the `migration` budget times the
  number of revisions. A run that has been going so long that such a test could outlive
  `suite_database_stale_hours` fails its setup, since another run's stale cleanup could drop the database while it
  works.

The report prints a deviation when the configuration file is there and the check is off, when `models_match` is
left out, and when `migration` is not in `suite_required_kinds`, since then a skipped test of the check does not
fail CI. A run with the check on refuses a value other than `alembic`, a configuration file that does not exist, a
`suite_kinds` without `migration`, and a missing Alembic or SQLAlchemy.

## Affected tests

While a change is being made, most of a large suite cannot fail because of it. `--suite-affected REF` runs the tests
the change affects and leaves the rest out; the whole suite still runs before a merge. Without the option nothing
changes.

```bash
pytest --suite-affected main
```

The change is every file that differs between `REF` and the working tree — committed, staged and unstaged, deleted
ones included — and every untracked file git does not ignore. A ref git does not know, or a rootdir outside a git
work tree, refuses the run; so does a test environment without `git` or where `git` cannot read the repository (see
"What it does not do yet"). The selection keeps no state: each run reads git and the project's Python files again
(about two seconds per thousand files) and builds their import graph with the standard library's `ast`.

What a change selects:

- **A changed test file**, and **a test module that imports a changed module**, directly or through other
  modules. An import is `import a.b`, `from a import b` (with every package `__init__.py` on the way, and `a/b.py`
  when `b` is a module), a relative import, and a string constant that names a project module
  (`"app.jobs.reconcile"`, `"app.jobs:main"`) — which covers `mock.patch` targets and `python -m` in a subprocess.
  A module name given as a constant to `import_module`, `__import__`, `run_module` or `pytest.importorskip`, or
  listed in `pytest_plugins`, is an import even without a dot (`"settings"`). A string that is a project `.py`
  file's path, or the end of one (`root / "scripts" / "gate.py"`), and a constant path given to `run_path` or
  `spec_from_file_location` are imports of that file. Every file also depends on the `__init__.py` of each package
  around it, a test file's too. Names resolve against the rootdir, `src/`, pytest's `pythonpath` and the folder
  pytest puts on `sys.path` for a test outside a package.
- **Everything under a `conftest.py`** that changed or imports a changed module.
- **The migration check**, when the Alembic configuration file, anything under its `script_location`, or a module
  the revisions or `env.py` import changes, or a file of `suite_migration_sources`.
- **Every test that reaches the database** (a kind outside `suite_pure_kinds` and `suite_no_database_kinds`, or a
  test of no kind) when the schema changes: a revision, a module a revision imports, `env.py`, the Alembic
  configuration, a file of `suite_migration_sources`, or a module the `suite_migrate` command runs or imports
  (`python scripts/migrate.py`, `python -m app.migrate`), since it builds the schema before any test. Code holding
  the Alembic configuration's file name or the migration folder's name as a string — the support code that builds
  the schema, a test that copies the environment — depends on the environment and runs on any change to it.

Code that loads modules by a name the graph cannot read — `import_module`, `__import__`, `run_module`,
`importorskip`, `run_path`, `spec_from_file_location`, `walk_packages`, `iter_modules`, `entry_points` on anything
but a string constant, a module-level constant, a loop over a module-level tuple of constants, or `pkg.__path__` of
a project package; a constant name that is neither in the project nor installed; a `pytest_plugins` that is not a
constant — and code that reads the source as data (`ast.parse`, `grimp`, `importlinter`, a `*.py` glob) or starts
Python through `sys.executable`, is affected by every Python change — when it lies in a top folder that holds
tests, by any change, and elsewhere by a change outside those folders, since product code does not load test code.
The report names such files;
`suite_affected_loads = file = path [path …]` says what one of them loads instead. Such a loader never stands in for
an import of a changed file: which files it loads is unknown, so a changed file nothing imports still runs the whole
suite (below) until a declaration names it.

The whole suite runs, and the report names the file, when the change holds:

- the project's configuration or lock file: `pyproject.toml`, `setup.cfg`, `setup.py`, `tox.ini`, `pytest.ini`,
  the ini file pytest read, `uv.lock`, `poetry.lock`, `Pipfile`, `Pipfile.lock`, `requirements*.txt`,
  `constraints*.txt` or `.python-version` at the rootdir, whatever is ignored;
- a `conftest.py` at the rootdir, changed or importing a changed module;
- a module of a pytest plugin the project loads — one of its own `pytest11` entry points in `pyproject.toml`, or a
  module named by `-p` — changed or importing a changed module, since every test runs under it;
- a file that is not Python, unless `suite_affected_ignore` or `suite_affected_map` names it or it belongs to the
  migration environment;
- a Python file that no test, `conftest.py` or migration environment reaches through imports — a script, a module a
  framework discovers, a test's data folder that a loader runs — unless ignored, mapped, or named on the right of
  `suite_affected_loads`;
- a Python file outside the rootdir, unless ignored (a pattern such as `../shared/*`).

A product declares the rest in `[tool.pytest.ini_options]`:

```toml
suite_affected_ignore = ["docs/*", "*.md", "web/*"]
suite_affected_map = ["app/locale/* = tests/unit/test_messages.py", "app/templates/* = app/rendering.py"]
suite_affected_loads = ["app/plugins/registry.py = app/plugins"]
```

Patterns are `fnmatch` patterns on the path relative to the rootdir, where `*` crosses folders. A mapped file
counts as a change to each path on the right; a folder there counts as a change to every Python file under it.
A path on the right of `suite_affected_map` or `suite_affected_loads` that is neither a Python file of the project
nor a folder holding one refuses the run, naming the setting and the line: a typo there would otherwise select
nothing.

The report gains a line — `affected since main: 214 of 26924 tests selected; 3 files changed` — with the reason
when the whole suite ran, and a second line naming the files that ran because they load by name. A run in which
nothing is affected passes. Under xdist every process decides for itself from the same working tree.

## The report

Every run ends with a `suite policy` section: tests, call time and setup time per kind, the slowest test of each,
the hang limit, the zone and locale, the outbound channels, the time spent in footprint checks, budget overruns,
required-kind skips, and every deviation the configuration declares.

## Settings

All in `[tool.pytest.ini_options]`. Every setting but `suite_env_prefixes` and `suite_migrate` has a default that
matches the rules above.

| Setting | Default |
|---|---|
| `suite_kinds` | `unit application database contract migration integration e2e` |
| `suite_origins` | `acceptance` (markers that say who wrote a test, not its kind) |
| `suite_pure_kinds` | `unit application`: neither database nor app |
| `suite_no_database_kinds` | `contract`: the app, not the database |
| `suite_rollback_kinds` | `database`: the database, never a committing fixture |
| `suite_database_fixtures` | the package's database fixtures and `db_url db_session engine migrated_engine` |
| `suite_app_fixtures` | `app client settings` |
| `suite_commit_fixtures` | `suite_committed_database_url suite_committed_engine suite_own_server_url` |
| `suite_extra_database_fixtures`, `suite_extra_app_fixtures`, `suite_extra_commit_fixtures` | none; the product's own fixtures, added to the lists above |
| `suite_required_kinds` | `database migration integration` |
| `suite_sleep_guard_kinds` | `unit application contract` |
| `suite_budgets` | `kind=seconds` lines overriding the default budgets |
| `suite_kind_check` | `true`; `false` only while an existing suite is being marked, and the report says so |
| `suite_kind_directories` | `true` |
| `suite_network_gate` | `true` |
| `suite_network_allow_hosts` | none |
| `suite_database_env` | `TEST_DATABASE_URL DATABASE_URL`; the first is the source, all set ones are redirected |
| `suite_database_unicode_probe` | `true` |
| `suite_stack_server` | `true`; `false` only until the product's tests move to a compose stack, and the report says so |
| `suite_database_stale_hours` | `6` |
| `suite_migrate` | required with a test database: the shell command that migrates the database the source variable names, or `none` for a product without migrations |
| `suite_migration_sources` | none: the migrations run at the start of every run. With the files and folders the migrated schema is made from — everything the migration command reads — the template is kept between runs |
| `suite_lock_timeout` | `5s` |
| `suite_env_prefixes` | required: names or prefixes of the product's environment variables, removed before the suite starts; `none` for a product that reads no environment of its own |
| `suite_timezone` | `Pacific/Chatham`; `UTC` or another zone is a stated choice the report prints |
| `suite_locale` | `C.UTF-8` |
| `suite_hang_factor` | `10`: the hard limit of a phase is its budget times this, never under 30 s; at least 1 |
| `suite_migration_check` | empty: the migration check is off; `alembic` turns it on |
| `suite_alembic_config` | `alembic.ini`: the Alembic configuration file the check reads, relative to the rootdir |
| `suite_migration_compare` | `true`; `false` leaves `models_match` out, and the report says so |
| `suite_migration_forward_only` | none: ids of revisions released before downgrades were required; the stairway upgrades them with rows present and never undoes them, and the report prints each as a deviation |
| `suite_affected_ignore` | none: patterns of files whose change no test depends on ([Affected tests](#affected-tests)) |
| `suite_affected_map` | none: `pattern = path [path …]`; a changed file that matches counts as a change to the paths |
| `suite_affected_loads` | none: `file = path [path …]`; what a file that loads modules by name loads |

Environment variables the package reads: `SUITE_BUDGET_FACTOR` multiplies every budget; `SUITE_POLICY_PG_BIN`
names the directory with `initdb` and `pg_ctl` when `pg_config` is not on the path.

Command-line options: `--suite-ci` (CI behaviour without the `CI` variable), `--suite-affected REF` (the tests
the change since `REF` affects), `--suite-noise` (the noisy run),
`--suite-fresh-template` (build the kept template again).

## Fixtures

| Fixture | Scope | Kinds | What it is |
|---|---|---|---|
| `suite_database_url` | session | not `unit`, `application`, `contract` | this process's database URL, spelled like the source variable; skips without one |
| `suite_engine` | session | as above | a SQLAlchemy engine on it (psycopg 3, `pool_pre_ping`, lock timeout) |
| `suite_connection` | test | as above | a connection in a transaction rolled back after the test |
| `suite_session` | test | as above | a session on that connection, `join_transaction_mode="create_savepoint"` |
| `suite_committed_database_url` | test | `migration`, `integration`, `e2e` | the database for real commits, copied back from the template afterwards |
| `suite_committed_engine` | test | as above | an engine on it |
| `suite_own_server_url` | session | as above | a migrated database on a throwaway cluster of the process's own |
| `suite_until_blocked` | test | as above | `suite_until_blocked(sessions=1, limit=5.0)`: wait until that many sessions wait on a lock |
| `suite_footprint` | test | not `unit`, `application`, `contract` | `with suite_footprint(connection) as change: …` then `change.assert_only(gained=…, lost=…, changed=…)`, or `change.assert_nothing_changed()` for a refusal |
| `suite_recorded_server` | test | any | `provider = suite_recorded_server("tests/recordings/bank")`; `provider.url`, `provider.requests` |

A footprint around a command:

```python
@pytest.mark.database
def test_a_bet_debits_the_wallet(suite_session, suite_connection, suite_footprint):
    with suite_footprint(suite_connection) as change:
        place_bet(suite_session, player, amount)
    change.assert_only(gained={"bets": 1}, changed={"wallets"})
```

A product with an async engine builds its own session on `suite_database_url` the same way `suite_session` is
built, and lists that fixture in `suite_extra_database_fixtures`. Engines that live across tests should ping
before use: a committed test's reset cuts their connections.

## Hooks

Defined in the product's `conftest.py`.

`pytest_suite_reference_noise(database_url)`: add plausible extra rows to every reference table of the template.
Called once per run with `--suite-noise`; the noisy run refuses to start without it.

`pytest_suite_outbound_channels()`: return `[(name, address), …]` for every channel the stand sends through —
`("mail", "smtp://127.0.0.1:1025")` — read from the settings the second process really uses. The run refuses to
start when one is not local; the report lists them, or says none were declared.

`pytest_suite_migration_rows(revision, table, serial)`: the rows the migration check's stairway puts into `table`
(`schema.table`) after `revision`. Asked before the generator, at the table's turn in each fill, and again with a
new `serial` whenever another table's key needs a further row of it; an empty list holds for the rest of the fill.
`None` lets the generator fill the table. A list of mappings fills it, each row overriding the generated values of
the columns it names; a value is anything psycopg sends, cast to the column's type. `serial` is a number the walk
never gives twice, to build unique values from. An empty list leaves the table as it is, unfilled, and the report
names it. Rows that are not mappings, a column the table does not have, an answer that is not a list of rows, an
exception the hook raises, or rows the database refuses fail step `rows`, naming the table.

`pytest_suite_reset_state()`: put back what a test may have left in the process — caches, rate limiters,
singletons. Called after the teardown of every test, in every process. The report counts the hooks it found.

## Recordings

One JSON file per route:

```json
{
  "passport": {
    "taken_at": "2026-10-02", "api_version": "2024-06-01", "request": "POST /v1/charges, card 4242, sandbox",
    "redacted": ["customer.email", "header:Set-Cookie"]
  },
  "request": {"method": "POST", "path": "/v1/charges"},
  "responses": [
    {"status": 429, "headers": {"Retry-After": "1"}, "json": {"error": "rate_limited"}},
    {"status": 200, "json": {"id": "ch_1", "status": "succeeded"}}
  ]
}
```

Call *n* gets response *n*; the last answers every later call, so "throttled, then the retry succeeds" is two
responses and no counter in the test. A recording that was not taken from the provider adds
`"constructed": "<why>"` to its passport.

`redacted` lists every field replaced by `"REDACTED"` before the recording was committed — a key path into the
JSON body (`customer.email`), `[]` for every element of a list (`cards[].number`), or `header:<name>` — and is
`[]` when the answer holds nothing to hide. Every listed field must be present and equal `REDACTED`, and every
`REDACTED` must be listed. Text bodies are not checked yet.

## What it does not do yet

- A `database` test that commits through the product's own fixture rather than the package's is not caught.
- Async SQLAlchemy fixtures; the product builds them on `suite_database_url`.
- Network failures in recorded answers (a body that trickles, a body cut short, a dropped connection).
- The stairway cannot decide whether a downgrade should delete, keep or restore rows, so a downgrade that deletes
  or rewrites rows without dropping a table or column, and a data-only revision whose downgrade does not undo its
  data, are not held. Data an upgrade moved into a table or column it created counts as the revision's own: a
  downgrade that drops such moved data without copying it back is seen only through the check's own row in it.
- After a refused downgrade the check finds its rows by the table's primary key, or its replica identity index. A
  table with neither is found by the rows' physical address: when the product's own trigger rewrites or deletes
  such a row (a counter cache, say), the check cannot tell which, fails `downgrade` and asks for a primary key.
- A table whose triggers forbid deleting or truncating its rows (an append-only journal) cannot be cleaned after a
  refused downgrade: the cleanup fails `downgrade` with the database's error. Getting past such a trigger takes
  the rights of the table's owner, which the check does not take.
- A table whose insert trigger or rule puts the row elsewhere (partitioning by triggers) cannot be filled.
- Once a refused downgrade makes the check empty a seeded table that refuses every generated row, that table stays
  empty until a later revision puts rows into it, and the tables whose key that may not be null points at it are
  left unfilled: the downgrades at those revisions are not checked for lost data in that table or in them, and the
  report says so on their lines. For a table that admits more rows than its seeds (a lookup whose check refuses the
  generated code, say), a row it accepts from `pytest_suite_migration_rows`, next to its seeds, avoids this: the
  refill puts that row back, and the tables keyed to it get rows again. For a table that admits a single row (a
  singleton), no answer avoids it in this release: a row collides with its seed at the fills before the cleanup, and
  an empty list makes the tables keyed to it fail instead. The emptied table's own line says the same.
- A table a revision creates empty and only a later revision seeds (a singleton, say) refuses the check's row while
  it holds none, so `rows` fails at the revision that creates it. Answer `[]` for it from the hook
  `pytest_suite_migration_rows`; a row from the hook would collide with the later seed.
- Coverage floors and mutation sampling.
- `--suite-affected` sees what Python imports and what a product declares. It does not see a test that reads a
  Python file as data without the calls it knows (`open()` on a source path, say), a subprocess that runs a script
  by a computed path, a dependency an import makes at run time through `sys.path` changes the graph does not
  resolve, a doctest in a text file, or a fixture a plugin outside the project provides. A test that depends on
  product code only through such a path is not selected by a change to that code; the whole suite before a merge
  catches it. Selection is per file: a changed module selects every test in a test file that imports it.
- `--suite-affected` needs `git` and the repository inside the test environment. A stack that mounts only the
  project folder into a container (`.:/package:ro`) breaks it in a git worktree: the worktree's `.git` is a file
  pointing at the main repository's `.git/worktrees/<name>`, outside the mount, and the run is refused with
  ``git rev-parse --is-inside-work-tree` failed: fatal: not a git repository: <that path>``. Mounting the main
  repository's `.git` at the same absolute path makes it readable. Where the container's user does not own the
  mounted folder (Linux, as a rule; Docker Desktop on macOS presents the files as the user's own), git refuses with
  `detected dubious ownership in repository`; `git config --global --add safe.directory /package` in the image, or
  `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/package` in the service's environment,
  lets it read. A slim image without `git` refuses the run too.
- The migration check runs Alembic only, and has been tried with a synchronous `env.py`; one that runs its
  migrations on an async engine has not been tried. It reads an ini file: Alembic's configuration kept in
  `pyproject.toml` (`[tool.alembic]`) is not read. Alembic 1.19 is the oldest version it supports, and CI runs the
  check on 1.19, the locked version and the newest release; a version without the step API it uses fails the
  check's setup with the installed version.
- What a product's `env.py` does before Alembic hands it the migration connection — Alembic creates its version
  table there — is outside the check's guard.
- A product's settings that read `.env` themselves while the tests run: the variables are removed, the file is
  not.
- `PGTZ` reaches libpq clients (psycopg); asyncpg ignores it, and its connections need the zone set by the
  product.
- A server of its own (`suite_own_server_url`) is started with `initdb` on the machine, not from the stack's
  image.

## Developing the package

The package's own suite runs on its own compose stack, next to its database, as the rules above ask of every
product:

```bash
docker compose run --rm tests
```

Arguments after `tests` go to pytest. `docker compose down -v` removes the stack with everything it wrote.

Each rule has a planted violation in `tests/`: an inner suite, run through `pytester`, that breaks the rule and
must fail. The database tests need a PostgreSQL server that names a compose stack; `SUITE_POLICY_SERVER_URL`
names it, and the stack sets it. On any other server they skip.

One test cannot run inside the stack yet. A server of its own is still started with `initdb`, which the `tests`
service does not have, so that test skips there and the report says so. It runs from the machine against the
stack's database:

```bash
docker compose up -d --wait postgres
port=$(docker compose port postgres 5432 | cut -d: -f2)
SUITE_POLICY_SERVER_URL=postgresql://postgres@127.0.0.1:$port/postgres uv run pytest tests/test_own_server.py
```

The other gates:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs the same gates, and the whole suite — the test of
a server of its own included — on Python 3.12 and 3.13 against the stack's PostgreSQL.

## License

[Apache License 2.0](LICENSE). Copyright 2026 Vlad Brusenskyi, see [NOTICE](NOTICE).
