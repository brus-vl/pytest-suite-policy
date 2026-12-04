# Changelog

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
