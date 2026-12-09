# Changelog

## 0.9.0 — unreleased

- `--suite-affected REF` runs the tests the change since `REF` affects: changed test files, test modules that
  import a changed module directly or through others, everything under a changed `conftest.py` or one that imports
  a changed module, the migration check when the migrations change, and every test that reaches the database when
  the schema does. The change is read from git, uncommitted and untracked files included; nothing is kept between
  runs. The whole suite runs, and the report names the file, for the project's configuration or lock file, a root
  `conftest.py`, a module of a pytest plugin the project loads, a non-Python file nobody declared, and Python that no
  test reaches through imports, whatever loaders the project has. Code that loads modules by a computed name, by a
  name neither in the project nor installed, reads the source as data or starts Python through `sys.executable` runs
  on every Python change. The report gains a line with the tests selected of the tests collected. Without the
  option nothing changes.
- Besides imports, the graph reads module names given as constants to `import_module`, `__import__`,
  `run_module`, `importorskip` and `pytest_plugins` (a one-word name too), constant paths given to `run_path` and
  `spec_from_file_location`, strings naming a project `.py` file or the migration environment's folder, and the
  `__init__.py` of every package around a file. The modules the `suite_migrate` command imports count as part of the
  schema.
- New settings `suite_affected_ignore`, `suite_affected_map` and `suite_affected_loads` declare what the import
  graph cannot see. A path on the right of `suite_affected_map` or `suite_affected_loads` that names no Python file
  of the project refuses the run.

## 0.8.1 — unreleased

- The stairway no longer fails a correct chain on a table that already holds rows — a singleton a revision seeds,
  say — when the database refuses the check's generated row on the table's own unique, primary-key, check or
  exclusion constraint or unique index. Such a table is left as it was, and so is a table whose keys that may not be
  null need a new row in it; the report names each one as a deviation, with the constraint. A table the check's own
  cleanup emptied, and that no fill has given a row since, counts as holding rows. Each table is filled inside a
  savepoint of its own, with its deferrable keys checked before the savepoint is released.
- A table whose keys need a new row in a seeded table the check's own cleanup emptied is left too; its line says
  it is not checked for lost data at those revisions, and README limits say when a hook row avoids this.
- An empty list from the hook `pytest_suite_migration_rows` is no longer an error: it leaves the table as it is,
  and the report names it.

## 0.8.0 — unreleased

- The generic migration check, second part: the `stairway` test. From an empty database, every revision is
  upgraded to with rows in every table it created or changed and every empty table, filled, downgraded on its own
  and compared with the schema before it, and upgraded to again and compared with the first upgrade. A downgrade
  that drops a table or column holding the check's rows fails, unless the revision declares
  `DESTRUCTIVE_DOWNGRADE = "<reason>"`, which the report prints as a deviation. A downgrade that raises having
  changed nothing is a refusal, retried after the last fill's rows are removed and then after the revision's
  tables are emptied. The hook `pytest_suite_migration_rows` gives rows where generated ones do not fit; the
  setting `suite_migration_forward_only` lists released revisions that are upgraded and never undone. The report
  prints one line per run with how far the walk got, its time, the refusals and the slowest revision.
- The stairway works in a database of its own (`…_mig1`), which the stale cleanup recognises too.
- After a refusal the check finds its rows by the table's primary key or replica identity index, so the
  product's own triggers may rewrite or delete them in between; a table with neither is found by the rows'
  physical address. When a foreign key keeps the rows from being removed one by one (an audit row a trigger
  added, say), the check goes straight to emptying the revision's tables. Tables whose triggers forbid deleting
  rows, and inserts a trigger or rule puts elsewhere, are stated limits.

## 0.7.0 — unreleased

- The generic migration check, first part. With `suite_migration_check = alembic` the Alembic configuration file
  (`suite_alembic_config`, `alembic.ini` by default) is collected as two tests of the `migration` kind: `one_head`
  (the chain has one head) and `models_match` (every revision applied to a fresh database of the check's own, then
  Alembic's comparison with the product's `target_metadata` finds nothing; `suite_migration_compare = false` leaves
  it out). Alembic runs in a process of its own, and every command checks it landed in the check's database. The
  `alembic` extra brings Alembic 1.19 or later. Off by default; a product with an `alembic.ini` and the check off
  sees a deviation in the report.
- The stale cleanup also recognises the check's databases (`…_mig2`).

## 0.6.0 — unreleased

The first release from this repository. Versions up to 0.5.0 were developed and installed from another
repository and are not part of this one's history; the list below is what changed since 0.5.0.

- With a test database, the run refuses a server whose `cluster_name` is not the checkout's compose project
  (`COMPOSE_PROJECT_NAME`, else the folder's name as Compose spells it), before it creates or drops anything
  there. **Action for products on 0.5.0:** start the test database with
  `postgres -c cluster_name=${COMPOSE_PROJECT_NAME}`, or set `suite_stack_server = false` until the tests move to
  a compose stack; the report then says so.
- The migrated template is kept between runs. A product names what its migrations are made of in
  `suite_migration_sources`; the template is built again only when those files, the migration command, the
  server's version or the base's locale change. `--suite-fresh-template` builds it on request, and a listed
  source that does not exist refuses the run. Without the setting the migrations run on every run, as before.
- The report no longer prints the "no migrations" deviation for a product that has migrations.
- The package's own suite runs on a compose stack of its own (`docker compose run --rm tests`).
- Licensed under the Apache License 2.0.
- The README explains every rule itself, and the plugin's messages name the README's sections.
- The package ships `py.typed`, and its own tests are type-checked as strictly as its code.
