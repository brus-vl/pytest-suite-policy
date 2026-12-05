# Stairway: tables a revision seeds itself (0.8.1)

## Task and why

A revision may create a table that holds exactly one row and seed that row in the same upgrade: a schema-version
or marker table with `id = 1` as its primary key and a `CHECK` that allows only that key. At 0.8.0 the stairway's
`rows` step puts one more row into every table the revision created; the database refuses it on the key or the
check, and a correct chain fails step `rows`. The hook `pytest_suite_migration_rows` cannot help: an empty list is
rejected, and any row it gives is refused the same way. A later revision that alters such a table (adds a column)
makes it "changed", so it is filled and fails too.

The fix: the check still tries its row in every table it fills today, and leaves a table as it is only when the
table already holds rows and the database refuses the check's row on one of the table's own unique, primary-key,
check or exclusion constraints. An empty list from the hook means "leave this table as the revision left it".
Both are printed in the report.

## Contract (interface)

Stubs (bodies to come):

- `src/suite_policy/row_generator.py`
  - `Left` — frozen dataclass `(revision: str, table: str, reason: str)`: a table one fill left as it was, and why.
  - `RowGenerator.left` — `list[Left]`, appended by every `fill`, in the order the tables were met.
  - `_own_deferrable_keys(connection, table) -> list[str]` — the schema-qualified names of the deferrable unique,
    primary-key and exclusion constraints of `table` and of its partitions.
- `RowGenerator.fill`, `tables_to_fill`, `Inserted`, `delete_inserted` keep their signatures.

**Fill transactions** (amends "Fill and cleanup transactions" of the generic-migration-check plan). One fill is
still one transaction under `SET CONSTRAINTS ALL DEFERRED`. Each table's rows — and the rows of any referenced table
filled first for them — are inserted inside a savepoint of their own. Before the savepoint is released, the
table's own deferrable unique, primary-key and exclusion constraints are set `IMMEDIATE` and back to `DEFERRED`, so a
refusal they would give at commit arrives inside the savepoint. Foreign keys stay deferred, so a cycle of deferrable
keys still closes at commit.

**Read order.** The decision to leave a table and the text that explains it come from the same error: its
SQLSTATE, the table its diagnostics name, and its constraint name.

## Acceptance criteria

S1. Which tables are filled is unchanged: every table the revision created (by name or anew under an old one) or
    changed, and every empty table, never the version table or a partition, in key order. A table the revision
    created and seeded is still chosen.
S2. When the database refuses a row the check generated (the hook answered `None`) with a unique violation, a check violation or an exclusion violation,
    the table its diagnostics name is the table being filled or one of its partitions, and that table held at least
    one row before this fill: the table's rows from this fill (and any referenced rows put in for them inside its
    savepoint) are rolled back, nothing of them is recorded for cleanup, the fill goes on with the next table, and
    the walk goes on.
S3. The same refusal on a table that held no rows before the fill fails step `rows` naming the table and the
    database's error, as at 0.8.0. A row the hook gave that the database refuses fails step `rows` as at 0.8.0,
    whatever the constraint and whether or not the table held rows: the product chose that row, and an empty list
    is its way to leave the table (S6).
S4. A not-null violation, a foreign key violation or any other error fails step `rows` as at 0.8.0, whether or not
    the table held rows.
S5. A deferrable primary key, unique or exclusion constraint (`DEFERRABLE INITIALLY DEFERRED` included) refuses inside
    the table's savepoint, so S2 and S3 hold for it too. A cycle of deferrable foreign keys closed by the hook's
    rows still fills.
S6. A hook answer of an empty list for a table leaves that table unfilled: nothing is inserted or recorded for it,
    and the fill goes on. `None` still means "generate one row"; every other answer is checked as at 0.8.0.
S7. The report prints, for every table left as it was, one deviation line naming the revision, the table and why:
    - refused (S2): `DEVIATION: stairway: revision <rev>: <table> was left as the upgrade left it, since the
      database refused the check's row (<constraint or error>); give rows through the hook
      pytest_suite_migration_rows to cover it`;
    - by the hook (S6): `DEVIATION: stairway: revision <rev>: the hook pytest_suite_migration_rows gave no rows for
      <table>, so it was left as the upgrade left it`.
S8. A table left as it was takes part in downgrade, re-upgrade and the model comparison like any other. Its rows
    count as before: rows a revision seeded into a table it created are that revision's own to drop; every row of a
    table that existed before the revision counts. In particular, for a revision that creates a singleton table
    (primary key `id`, `CHECK (id = 1)`) and seeds its row:
    - a downgrade that drops the table passes, with no lost data and no refusal;
    - a downgrade that refuses while the table holds rows passes after the second cleanup stage, with 2 refusals;
    - a later revision that adds a column to that table passes, leaving it as it was, and a downgrade of that later
      revision that drops the table's data would still fail as lost data.
S9. A later table whose foreign key points at a table left as it was takes one of its existing rows.
S10. README ("The stairway" step 2, the hook, the limits) and CHANGELOG (0.8.1) state the behaviour; the version is
     0.8.1.

## Requirements checklist

| Need | Criterion |
|---|---|
| A seeded singleton does not fail a correct chain | S2, S8 |
| Seeded lookup tables keep the check's row | S1, S2 (a table that takes the row is filled) |
| A singleton changed by a later revision does not fail | S1, S2, S8 |
| Late (deferred) refusals count the same | S5 |
| Real fill errors still fail | S3, S4 |
| The product can say "leave this table" | S6 |
| Nothing is left unseen | S7 |
| The rest of the walk still covers the table | S8, S9 |
| Documented | S10 |

## Intent checklist diff

The blind checklist (20 items) against the criteria:

| Item | Covered by / out of scope |
|---|---|
| 1 a correct singleton chain passes | S2, S8 |
| 2 other tables as strict as before | S1, S2 (only refused tables that held rows are left) |
| 3 both conditions; an empty table that refuses fails | S2, S3 |
| 4 deferred refusals; the right table; other tables' rows kept | S5; S2 (diagnostics name the table; the savepoint is per table) |
| 5, 6 not-null, foreign key and other errors fail | S4 |
| 7 no traces of the attempt | S2 (rolled back to the table's savepoint) |
| 8 every left table in the report | S7 |
| 9 visible in a green run | S7: deviations are printed in the report of every run (README says so, S10) |
| 10, 11 the hook's empty list; told apart in the report | S6, S7 (two different lines) |
| 12 hook rows refused still fail | S3 (added after the checklist) |
| 13 other wrong hook answers still fail | S6 |
| 14 downgrade, re-upgrade, comparison still run | S8 |
| 15 rows of an earlier table count; seeded rows of a created table are the revision's own | S8 |
| 16 the decision holds for one revision only | S1 (chosen afresh at every revision) |
| 17 refusal cleanup with a left table | S8 (second stage empties it; 2 refusals) |
| 18 a business CHECK refusing a generated value on a table that holds rows is now left, not failed | accepted cost: the table is named in the report (S7) with the hook hint; generated keys start above the small keys products seed, so a key collision with a seed does not happen by chance |
| 19 the same chain gives the same report | the generator's values come from one counter per walk, so the attempts are the same each run |
| 20 README and CHANGELOG; the empty list is no longer an error | S10; the CHANGELOG says so; a patch version, since a correct chain failed at 0.8.0 |

## Assumptions made

| Assumption | Rests on | Consequence |
|---|---|---|
| The skip is keyed on "held rows before this fill", not on who put them in | D14/D21 identity rules make "created by this revision" a separate read; the singleton changed by a later revision is the same failure | One read (`_empty` before the insert) decides it |
| A refusal counts only when its diagnostics name the table being filled or its partition | `_table_named` already reads the table from the error's diagnostics (row_generator.py) | A refusal on a referenced table filled for it is judged in that table's own savepoint |
| Check constraints are never deferrable in PostgreSQL, so only unique, primary-key and exclusion constraints are set `IMMEDIATE` | PostgreSQL documentation on `SET CONSTRAINTS` | Foreign keys stay deferred |
| Report lines are deviations | the stairway's existing deviations (forward-only, deliberate drops) | A skipped table is visible in every run's report |
| No new setting | minimalism; the hook already gives per-table control | — |

## Decided during implementation

| # | Fork | Chosen | Why | Alternative | How to undo | Kind | Verdict |
|---|---|---|---|---|---|---|---|

## Out of scope

- Data-only revisions, and downgrades that delete or rewrite rows without dropping a table or column (unchanged
  limit).
- A table whose upgrade seeds rows that no generated or hook row can join and that holds no rows yet: it still
  fails `rows` (S3); the product gives rows through the hook.

## Size

Small: `row_generator.py` (`fill`, `_fill_table`, `_ask`), `migration_check.py` (deviation lines), README,
CHANGELOG, version.
