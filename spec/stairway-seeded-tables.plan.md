# Stairway: tables that take no more rows (0.8.1)

## Task and why

A revision may create a table that holds exactly one row and seed that row in the same upgrade: a schema-version
or marker table with `id = 1` as its primary key and a `CHECK` that allows only that key. At 0.8.0 the stairway's
`rows` step puts one more row into every table the revision created; the database refuses it on the key or the
check, and a correct chain fails step `rows`. The hook `pytest_suite_migration_rows` cannot help: an empty list is
rejected, and any row it gives is refused the same way. A later revision that alters such a table (adds a column)
makes it "changed", so it is filled and fails too.

The fix: the check still tries its row in every table it fills today, and leaves a table as it is only when the
table already holds rows and the database refuses the check's generated row on one of the table's own unique,
primary-key, check or exclusion constraints. An empty list from the hook means "leave this table as it is". Every
table left is named in the report.

## Contract (interface)

Stubs (bodies to come):

- `src/suite_policy/row_generator.py`
  - `Left` — frozen dataclass `(revision: str, table: str, cause: str, detail: str, emptied_at: str | None,
    target_emptied_at: str | None)`: a table one fill left as it was. Two independent facts, and one more for
    `key`:
    - why it was left — `cause` is `"refused"` (S2; `detail` is the constraint or unique index name the database
      reported), `"key"` (S9; `detail` is the table at the end of the key chain that takes no new row,
      `schema.table`) or `"hook"` (S6; `detail` is empty);
    - what "holds rows" rested on, for `refused` and `key` — `emptied_at` is `None` when the table held rows when
      its savepoint opened, and otherwise the revision `RowGenerator.emptied` held for its oid, read at the moment
      of the decision; it is always `None` for `hook`;
    - for `key`, `target_emptied_at` is the revision `RowGenerator.emptied` held for the table at the end of the
      chain when that table counted as holding rows only because the walk emptied it, read at its refusal; `None`
      otherwise and for the other causes.
    `table` is `schema.table`.
  - `RowGenerator.left` — `list[Left]`, appended by every fill that completes, at most one entry per table per
    fill, in the order the tables were chosen.
  - `RowGenerator.emptied` — `dict[int, str]`: the oid of each table the walk's own cleanup emptied (second stage),
    mapped to the revision whose cleanup first emptied it. The walk records every table the second stage's
    `TRUNCATE … CASCADE` emptied: each table `empty_tables` returns, every table under it (partitions at every
    level and inheriting children, read from `pg_inherits`), and the partition root of each partition among them.
    S2 treats these tables as holding rows. Keyed by oid, so a table created anew under the same name is not in it.
    The walk adds to it; the generator removes an oid when a fill puts a row into that table (Decided 2).
  - `_own_deferrable_keys(connection, table) -> list[str]` — the schema-qualified, quoted names of the deferrable
    unique, primary-key and exclusion constraints of `table` and of all its partitions, at every level.
- `src/suite_policy/migration_check.py`
  - `left_deviations(left: Sequence[Left]) -> list[str]` — the report lines of S7, one per `(cause, table,
    detail, emptied_at, target_emptied_at)`, in the order each first appeared; built from the `Left` records alone.
- `RowGenerator.fill`, `tables_to_fill`, `Inserted`, `delete_inserted` keep their signatures.

**Fill transactions** (amends "Fill and cleanup transactions" of the generic-migration-check plan). One fill is
still one transaction under `SET CONSTRAINTS ALL DEFERRED`. Each table's rows are inserted inside a savepoint of
their own; a referenced table filled first for them gets a nested savepoint inside it. Before a savepoint is
released, `_own_deferrable_keys` of its table are set `IMMEDIATE` and back to `DEFERRED`, so a refusal they would
give at commit arrives inside the savepoint. Foreign keys stay deferred, so a cycle of deferrable keys still closes
at commit. A savepoint rolled back takes with it every row put in inside it, and the entries of `inserted` added
inside it.

**Read order.** The decision to leave a table and the text that explains it come from the same error: its
SQLSTATE and its constraint name, checked against the catalogue for the table being filled.

## Acceptance criteria

S1. Which tables are filled is unchanged: every table the revision created (by name or anew under an old one) or
    changed, and every empty table, never the version table or a partition, in key order. A table the revision
    created and seeded is still chosen.
S2. A table chosen for the fill is left as it was when all of these hold:
    - the row refused is one the check generated (the hook answered `None` for the table);
    - the SQLSTATE is a unique violation (23505), a check violation (23514) or an exclusion violation (23P01);
    - the error names a constraint, and that name is a unique, primary-key, check or exclusion constraint, or a
      unique index, of the table being filled or of one of its partitions (at any level) — not of a domain, not of
      another table;
    - the table, read through itself with its partitions and inheriting children, holds at least one row when its
      savepoint opens, or the walk's own cleanup emptied it earlier (`RowGenerator.emptied`).
    Then its savepoint is rolled back, nothing of it is recorded for cleanup, one `Left(cause="refused")` is
    appended (with `emptied_at` set when the table held no rows and counted only through `RowGenerator.emptied`),
    the fill goes on with the next table, and the walk goes on.
S3. Any refusal that misses one of S2's conditions fails step `rows` naming the table and the database's error, as
    at 0.8.0: a refusal on a table that holds no rows; a refused row the hook gave; "no partition of relation …
    found for row" (23514 without a constraint); a domain's check; a constraint of another table (a trigger
    writing elsewhere); a not-null or foreign key violation; any other error. An empty list is the product's way
    to leave a table (S6).
S4. Failures that are not refusals by the database fail `rows` as at 0.8.0 on any table: an insert that returns no
    row (D26), a hook that raises or gives rows that are not mappings (D18), a cycle of not-null keys.
S5. A deferrable primary key, unique or exclusion constraint (`DEFERRABLE INITIALLY DEFERRED` included), on the table
    or on any of its partitions, refuses inside the table's savepoint, so S2 and S3 hold for it. A constraint name
    that needs quoting works. A cycle of deferrable foreign keys closed by the hook's rows still fills.
S6. A hook answer of an empty list for a chosen table, at its own turn, leaves it unfilled: nothing is inserted or
    recorded for it, one `Left(cause="hook")` is appended, and the fill goes on. An empty list for a table the hook
    is asked about only for another table's key (S9) makes that table take no new row and appends no `Left` for
    it. `None` still means "generate one row"; any other
    answer is checked as at 0.8.0.
S7. The report prints, after the stairway's other deviations, one line per `(cause, table, detail, emptied_at,
    target_emptied_at)`,
    listing the revisions in order. `<state>` is `as it was` when `emptied_at` is `None`, and `empty, as the
    check's own cleanup left it at revision <emptied-at>` otherwise:
    - refused: `DEVIATION: stairway: <table> was left <state> at revision <rev>[, <rev>…], since the database
      refused the check's row on <constraint>; <ask>`, where `<ask>` is `if it can take no more rows, answer []
      for it from the hook pytest_suite_migration_rows, otherwise give a row it accepts` when `emptied_at` is
      `None`, and `it holds no rows only because of the check's own cleanup: a row it accepts next to the rows it
      held, from the hook pytest_suite_migration_rows, keeps the tables keyed to it checked, and a table that
      admits a single row has no such row` otherwise;
    - key: `DEVIATION: stairway: <table> was left <state> at revision <rev>[, …], since its keys need a new row in
      <target>, which <target> does not take[, as the check's own cleanup emptied it at revision <X>, so <table>
      is not checked for lost data at those revisions]`, where
      `<target>` is `detail`, the table at the end of the chain (S9), and the bracketed part is printed when
      `target_emptied_at` is `<X>`;
    - hook: `DEVIATION: stairway: the hook pytest_suite_migration_rows gave no rows for <table> at revision
      <rev>[, …], so it was left as it was`.
    "revision" becomes "revisions" for more than one. A fill and the refill after the same revision's re-upgrade
    add the revision once. Lines from a forward-only revision's fill are printed; a fill that fails `rows` adds
    none (its transaction is rolled back, and the failure says what happened). When the walk fails or is
    interrupted later, the lines of the fills completed before are printed with the failure, as the stairway's
    other deviations are. The same chain prints the same
    lines in the same order on every run.
S8. A table left as it was takes part in downgrade, re-upgrade and the model comparison like any other. Its rows
    count as before: rows a revision seeded into a table it created are that revision's own; every row of a table
    that existed before the revision counts. For a revision that creates a singleton table (one that admits a single
    row: primary key `id` with `CHECK (id = 1)`, a unique index on a constant expression, or an exclusion constraint
    that admits one row) and seeds its row:
    - a downgrade that drops the table passes, with no lost data and no refusal, and one refused line;
    - a downgrade that refuses while the table holds rows passes after the second cleanup stage, with 2 refusals;
      the first stage has nothing of the singleton to remove, and removes only the rows of other tables of the
      same fill;
    - a later revision that adds a column to the singleton passes, leaving it as it was; a downgrade of that later
      revision that drops the table's data still fails as lost data;
    - when that later revision's downgrade refuses and the second stage empties a singleton made by
      `CHECK (id = 1)`, the refill after the re-upgrade and every later fill leave it empty (S2, emptied by the
      walk) instead of failing, since the check refuses any generated `id`; the report prints its refused line with
      the `empty, as the check's own cleanup left it at revision …` state (S7), separate from the refused line of
      the fills before the emptying. A singleton made by a unique index or an exclusion constraint, once emptied,
      takes the check's generated row at the refill like any empty table, and that fill adds no line for it. The
      refill's rows stay for the rest of the walk, as they do in every table, so later fills judge the singleton
      by S2 as a table that holds rows: a later revision that changes it leaves it with a refused line in the
      `as it was` state.
S9. A table V takes no new row in a fill when a row generated for it was refused under S2's first three conditions
    while V holds rows or its oid is in `RowGenerator.emptied`, or when the hook answered `[]` for V. (A refusal on
    V that holds no rows fails `rows` under S3, naming V.) When a chosen table T needs a new row in V — through a
    not-null foreign key with no free referenced row or an empty referenced table, directly or along a chain of
    such keys T → U → … → V:
    - if T's rows are generated (the hook answered `None` for T) and either T holds rows (S2's last condition) or
      V takes no new row solely because the walk's own cleanup emptied it (V was refused while holding no rows,
      counting only through `RowGenerator.emptied`), T is left as it was with one `Left(cause="key", detail=V)`,
      its `emptied_at` set as in S2 and `target_emptied_at` set to the revision of V's emptying in the second
      case. A V the chain itself left empty, or one the hook answered `[]` for, never leaves a T that holds no
      rows;
    - otherwise `rows` fails naming T and saying that V takes no new row; this includes hook rows for T whose key
      still needs that row, as S2 says of hook rows.
    Tables between T and V get no `Left` for that attempt; V gets a `Left` only from its own attempt as a chosen
    table. A referencing table whose key can use an existing referenced row takes it. A table's foreign keys are
    followed in the order of their constraint names, at every level of the chain; the first one that needs a new
    row in a table that takes none ends T's attempt, and its V is the `detail`, so a table with keys to two such
    tables always names the same one.
S10. Values the check cannot make acceptable, on a table that holds rows: a unique column of a type without room
     (boolean, enum, smallint that wraps, short text, times) whose generated value collides with the check's own
     earlier row or the revision's seeds, and a check constraint of the table that the generated value does not meet
     (a business rule such as a code format). Such a table is left as it was under S2, with the refused line. This
     supersedes "Keys and their scope" of the generic-migration-check plan (the sentence "a unique constraint on one
     fails `rows` as in 25 unless the hook covers it"), its criterion 25 and README step 2 ("a table that cannot be
     filled fails here") for tables that hold rows; a table that holds none still fails `rows`.
S11. README ("The stairway" step 2, the hook, the limits), the `row_generator` module docstring and CHANGELOG
     (0.8.1) state the behaviour; the CHANGELOG says that an empty list from the hook is no longer an error. The
     version is 0.8.1.

## Superseded statements and tests

| Old statement | Where | Now |
|---|---|---|
| "An empty list … fail step `rows`" (hook) | generic-migration-check plan, Contract hook bullet and criterion 27; README hook paragraph | S6 |
| "a unique constraint on one fails `rows` as in 25 unless the hook covers it" | generic-migration-check plan, "Keys and their scope" | S10 |
| "A table the generator cannot fill and the hook does not cover fails …" | generic-migration-check plan, criterion 25 | S2, S9, S10: only for a table that holds no rows, or when the refused row came from the hook |
| "A table that cannot be filled fails here" | README, "The stairway" step 2 | S2, S9, S10, the same narrowing |
| "every table … gets one row" | generic-migration-check plan, criterion 24 | S1–S2, S6, S9: chosen tables still get a row unless left, and each left one is reported |
| "A table neither the generator nor the hook can fill is never skipped" | `row_generator` module docstring | S2, S6, S9 |
| "Asked once per table per fill" (hook) | generic-migration-check plan, Contract hook bullet; README hook paragraph | Decided during implementation, row 1 |

Existing tests whose expected outcome changes:

- `tests/test_stairway_rows.py::test_an_empty_list_from_the_hook_fails_the_rows_step_naming_the_table` — S6.
- `tests/test_row_generator.py::test_a_hook_that_answers_with_no_rows_fails_the_fill_and_leaves_the_table_empty`
  — S6.
- `tests/test_stairway_rows.py::test_a_unique_column_of_a_type_without_room_for_it_fails_when_the_table_is_filled_again`
  — S10.

## Requirements checklist

| Need | Criterion |
|---|---|
| A seeded singleton does not fail a correct chain | S2, S8 |
| Seeded lookup tables keep the check's row | S1, S2 (a table that takes the row is filled) |
| A singleton changed by a later revision does not fail | S1, S2, S8 |
| A singleton emptied by the walk's own cleanup does not fail later | S2, S8 |
| A child keyed one-to-one to a singleton does not fail | S9 |
| Late (deferred) refusals count the same | S5 |
| Real fill errors still fail | S3, S4 |
| The product can say "leave this table" | S6 |
| Nothing is left unseen, and the advice works | S7 |
| The rest of the walk still covers the table | S8; except a table that refuses every generated row, from the walk's own emptying of it until a revision puts rows into it again: neither it nor the tables keyed to it are checked for lost data then (Decided 5, 6; a hook row covers a table that admits more rows than its seeds; putting the emptied seeds back is a separate task) |
| Documented | S11 |

## What the feature must do

What the feature must do (20 items), against the criteria:

| Item | Covered by / out of scope |
|---|---|
| 1 a correct singleton chain passes | S2, S8 |
| 2 other tables as strict as before | S1, S2, S6, S9. Left are only chosen tables of three kinds: one the hook answered `[]` for at its own turn (S6); one whose generated row the database refused on its own constraint or unique index while it held rows or had been emptied by the walk (S2); one with generated rows that held rows or had been emptied by the walk, whose not-null keys need a new row in a table that takes none (S9) |
| 3 both conditions; an empty table that refuses fails | S2, S3 |
| 4 deferred refusals; the right table; other tables' rows kept | S5; S2 (the constraint is checked against the table); the savepoint is per table |
| 5, 6 not-null, foreign key and other errors fail | S3, S4 |
| 7 no traces of the attempt | S2 (rolled back to the table's savepoint) |
| 8 every left table in the report | S7 |
| 9 visible in a green run | S7: deviations are printed in the report of every run (README says so, S11) |
| 10, 11 the hook's empty list; told apart in the report | S6, S7 (separate lines) |
| 12 hook rows refused still fail | S3 |
| 13 other wrong hook answers still fail | S6, S4 |
| 14 downgrade, re-upgrade, comparison still run | S8 |
| 15 rows of an earlier table count; seeded rows of a created table are the revision's own | S8 |
| 16 the decision holds for one revision only | S1 (chosen afresh at every revision) |
| 17 refusal cleanup with a left table | S8 |
| 18 a business CHECK or a type without room refusing a generated value on a table that holds rows is now left | accepted cost, S10: the table is named with the advice (S7), and it keeps the check's earlier row or the revision's seeds |
| 19 the same chain gives the same report | S7 |
| 20 README and CHANGELOG; the empty list is no longer an error | S11; a patch version, since a correct chain failed at 0.8.0 |

## Assumptions made

| Assumption | Rests on | Consequence |
|---|---|---|
| "Holds rows" is read through the table as filled, with partitions and inheriting children, when its savepoint opens | `_empty` in `row_generator.py` reads the table without `ONLY`, as `tables_to_fill` does; a table filled earlier in the same fill counts its rows | One read per table, before its own insert |
| The constraint must belong to the table or its partitions: by name and relation in `pg_constraint`, or as a unique index (`pg_index.indisunique`) of the table or a partition, whose name a unique violation reports when the index is not a constraint | `_table_named` already reads the error's diagnostics; a domain check and "no partition found" carry no such name | Those still fail `rows`; a singleton made with `CREATE UNIQUE INDEX … ((true))` is left like one made with a key |
| A table that holds rows and whose not-null key needs a new row in a table that takes none is left (S9), though the database refused no row of its own | settled at plan approval; the alternative, failing with advice to answer `[]` for it, would make the product answer `[]` for every child of a singleton | Its line names the table at the end of the chain; hook rows for it still fail |
| Check constraints are never deferrable in PostgreSQL, so only unique, primary-key and exclusion constraints are set `IMMEDIATE` | PostgreSQL documentation, `SET CONSTRAINTS` | Foreign keys stay deferred |
| A table the walk's own second cleanup stage emptied counts as holding rows, recognised by oid | the old plan's assumption "After a refusal": later revisions run without the earlier revisions' data; the old plan's D14 judges "created" by identity, not name | The table counts as emptied until a fill puts a row into it (Decided 2); its line says the walk emptied it, from `Left.emptied_at` (S7); a table dropped and created anew is judged afresh |
| Report lines are deviations, aggregated per `(cause, table, detail, emptied_at, target_emptied_at)` | the stairway's existing deviations; a hook answering `[]` for an always-empty table would otherwise print at every revision | At most one line per left table, cause, detail and revision of emptying |
| No new setting | minimalism; the hook gives per-table control | — |

## NFRs

- Time: per chosen table, at most one savepoint, one catalogue read for its deferrable keys, two `SET CONSTRAINTS`
  and, on a refusal, one catalogue read for the constraint — plus the same for each referenced table filled for
  its keys. These are upper bounds; a refusal at the insert or an empty hook answer does less. They are not counted
  by a test: the gate is the stairway's existing time budget. This is small against a revision's upgrade and downgrade; the
  stairway's budget (criteria 32/33 of the old plan) is unchanged, and the existing budget tests stay green.
- Compatibility: a patch release. Chains that failed `rows` at 0.8.0 for a table that holds rows and refuses a
  generated row now pass with a deviation; an empty list from the hook is no longer an error. No passing chain
  starts failing.
- Report volume: at most one line per `(cause, table, detail, emptied_at, target_emptied_at)`, whatever the length
  of the chain.

## Decided during implementation

| # | Fork | Chosen | Why | Alternative | How to undo | Kind | Verdict |
|---|---|---|---|---|---|---|---|
| 1 | A table needed again in one fill for another table's key, after the hook already answered for it | An empty list holds for the rest of the fill (the table takes no new row, S9); any other answer is asked for again with a new serial, as at 0.8.0. README says so instead of "asked once" | Asking again let a later `None` undo an earlier `[]`; replaying hook rows built from `serial` would collide on their own key and fail a chain that passed at 0.8.0 | Replay the first answer whatever it was | `RowGenerator._declined` | technical | — |
| 2 | When a table stops counting as emptied by the walk | A fill that puts a row into it takes its oid out of `RowGenerator.emptied` | Otherwise a later revision that empties it on its own is excused by an unrelated earlier cleanup, and its line says something false | Keep the mark for the rest of the walk | the `emptied.pop` in `_fill_table` | technical | — |
| 3 | A table created after the walk emptied the singleton its not-null key points at | It is left with a key line naming the emptying (S9), since in the product the singleton's seed is there; a chain that leaves the singleton empty itself still fails | The failure came only from the check's own cleanup; the operator set the boundary | Fail with advice to answer `[]` for it | the `missing.emptied_at` condition in `_fill_chosen` | business | — |
| 4 | Advice in the S9 failure | Says which happened (the refused constraint, or the hook's empty list), and advises rows pointing at existing rows only when the table at the end of the chain holds some, else `[]` | The advice must be one the product can follow | One fixed sentence | `_fill_chosen` | technical | — |
| 5 | The cost of row 3: tables keyed to a seeded table the walk emptied are not checked for lost data at the revisions it stays empty | The key line says so for the revisions it lists (a later revision may seed the table again), and README limits name the case by the kind of table: for one that admits more rows than its seeds, a hook row it accepts next to them avoids it; for one that admits a single row, no hook answer does in this release (a row collides with its seed at the fills before the cleanup, and `[]` fails the tables keyed to it); putting the emptied seeds back is a separate task | A patch release should not grow a new cleanup behaviour; the loss must be visible in the report and the docs | Put back the rows the second stage emptied in tables the revision did not create | the key-line clause in `_left_line`; the README bullet | business | — |
| 6 | What the refused line says to the product when the table is empty only because the walk emptied it | It states that the check's own cleanup removed what the table held, that a hook row it accepts next to those rows keeps the tables keyed to it checked, and that a table admitting a single row has no such row; it never advises `[]` | The code cannot tell a table that admits a single row from one that admits more. For a single-row table a hook row collides with the seed at the earlier fills; for a table with a business check a valid hook row is the one remedy that keeps its children checked; `[]` makes every later child fail under row 3's exception, which covers only a table whose generated row was refused | The same advice in both states; or treating a walk-emptied table the hook declined like a refused one in S9 | the `ask` text in `_left_line` | business | — |

## Out of scope

- Data-only revisions, and downgrades that delete or rewrite rows without dropping a table or column (unchanged
  limit).
- A table created empty that can only take rows a later revision of the product puts in (a singleton seeded by a
  later revision): its generated row is refused while it holds no rows, so `rows` fails at the creating revision
  (S3). The product answers `[]` for it from the hook; a row from the hook would collide with the later seed.

## Size

Small: `row_generator.py` (`fill`, `_fill_table`, `_key_values`, `_ask`), `migration_check.py` (the walk's emptied
tables and the report lines), README, CHANGELOG, version.
