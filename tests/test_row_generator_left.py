"""Tables a fill leaves as they were, at the level of the generator (S2 to S6, S9).

A table whose generated row the database refuses on its own key or check, while the table holds
rows, is left as it is; so is one the hook gave no rows for, and one whose not-null keys need a new
row in a table that takes none. Each is one ``Left`` record. Every other failure still raises
``CannotFill``. Whole chains through ``stairway`` are in ``test_stairway_left_tables``; here each
case is one table or three, so a failure names the rule that broke.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence

import psycopg
import pytest

from suite_policy.database import DatabaseUrl
from suite_policy.row_generator import (
    CannotFill,
    Left,
    RowGenerator,
    RowsFor,
    _own_deferrable_keys,
    delete_inserted,
)
from suite_policy.schema_snapshot import read_schema

pytestmark = pytest.mark.integration

VERSIONS = "public.alembic_version"
Rows = Sequence[Mapping[str, object]] | None
Connection = psycopg.Connection[tuple[object, ...]]


@pytest.fixture
def connection(scratch: DatabaseUrl) -> Iterator[Connection]:
    with psycopg.connect(scratch.libpq, autocommit=True) as opened:
        yield opened


def _generator(rows_for: RowsFor | None = None) -> RowGenerator:
    return RowGenerator(rows_for or (lambda revision, table, serial: None), VERSIONS)


def _run(connection: Connection, *statements: str) -> None:
    for statement in statements:
        connection.execute(statement)


def _count(connection: Connection, table: str) -> int:
    (row,) = connection.execute(f"select count(*) from {table}").fetchall()
    return int(str(row[0]))


def _oid(connection: Connection, table: str) -> int:
    (row,) = connection.execute(f"select '{table}'::regclass::oid").fetchall()
    return int(str(row[0]))


def _answering(answers: Mapping[str, Rows]) -> RowsFor:
    """A hook that answers the tables named and ``None`` for the rest."""
    return lambda revision, table, serial: answers.get(table)


# --- S1: which tables are chosen is unchanged ---------------------------------------


def test_a_created_and_seeded_singleton_is_chosen_and_an_unchanged_one_only_when_it_is_empty(
    connection: Connection,
) -> None:
    before = read_schema(connection, VERSIONS)
    _run(connection, *CHECK_SINGLETON)
    generator = _generator()
    current = read_schema(connection, VERSIONS)

    assert generator.tables_to_fill(connection, before, current) == ["public.app_state"]
    assert generator.tables_to_fill(connection, current, current) == [], "it holds its seed"

    _run(connection, "truncate app_state")

    assert generator.tables_to_fill(connection, current, current) == ["public.app_state"]


def test_the_hook_is_asked_about_a_seeded_singleton_though_the_table_will_be_left(
    connection: Connection,
) -> None:
    _run(connection, *CHECK_SINGLETON)
    asked: list[str] = []

    def hook(revision: str, table: str, serial: int) -> Rows:
        asked.append(table)
        return None

    generator = _generator(hook)
    generator.fill(connection, "0001", ["public.app_state"])

    assert asked == ["public.app_state"]
    assert len(generator.left) == 1


# --- S2: a table that holds rows and refuses the check's row is left ---------------------------

CHECK_SINGLETON = (
    "create table app_state (id integer primary key, constraint only_one check (id = 1))",
    "insert into app_state values (1)",
)

# table, statements that create it (the last one seeds it), the constraint the database names
LEFT_BY = {
    "a primary key and a check": (
        "app_state",
        CHECK_SINGLETON,
        "only_one",
    ),
    "a unique index on a constant": (
        "app_state",
        (
            "create table app_state (id integer primary key, label text)",
            "create unique index one_row on app_state ((true))",
            "insert into app_state values (1, 'seeded')",
        ),
        "one_row",
    ),
    "an exclusion constraint": (
        "app_state",
        (
            "create table app_state (id integer primary key, label text,"
            " constraint one_row exclude using btree ((true) with =))",
            "insert into app_state values (1, 'seeded')",
        ),
        "one_row",
    ),
    "a unique column of a type with no room for a second value": (
        "flags",
        (
            "create table flags (id integer primary key,"
            " flag boolean constraint flags_flag_key unique)",
            "insert into flags values (1, false)",
        ),
        "flags_flag_key",
    ),
    "a business rule the generated value does not meet": (
        "codes",
        (
            "create table codes (id integer primary key, code text not null unique,"
            " constraint code_format check (code ~ '^C-[0-9]+$'))",
            "insert into codes values (1, 'C-1')",
        ),
        "code_format",
    ),
    "a primary key that is deferrable initially deferred": (
        "app_state",
        (
            "create table app_state (flag boolean not null,"
            " constraint app_state_flag primary key (flag) deferrable initially deferred)",
            "insert into app_state values (false)",
        ),
        "app_state_flag",
    ),
    "a deferrable exclusion constraint": (
        "app_state",
        (
            "create table app_state (id integer primary key, label text,"
            " constraint one_row exclude using btree ((true) with =)"
            " deferrable initially deferred)",
            "insert into app_state values (1, 'seeded')",
        ),
        "one_row",
    ),
}


def test_a_check_singleton_that_holds_its_seed_is_left_as_it_was_and_the_fill_goes_on(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create table a_first (id integer primary key)",
        *CHECK_SINGLETON,
        "create table z_last (id integer primary key)",
    )
    generator = _generator()

    inserted = generator.fill(
        connection, "0001", ["public.a_first", "public.app_state", "public.z_last"]
    )

    assert [entry.table for entry in inserted] == ["public.a_first", "public.z_last"]
    assert generator.left == [Left("0001", "public.app_state", "refused", "only_one", None)]
    assert _count(connection, "a_first") == 1, "the table before it keeps its row"
    assert _count(connection, "z_last") == 1, "and the table after it gets one"
    assert _count(connection, "app_state") == 1, "the seed is all it holds"


def test_nothing_of_a_left_table_is_recorded_so_cleanup_removes_only_the_other_rows(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create table a_first (id integer primary key)",
        *CHECK_SINGLETON,
        "create table z_last (id integer primary key)",
    )
    inserted = _generator().fill(
        connection, "0001", ["public.a_first", "public.app_state", "public.z_last"]
    )

    gone = delete_inserted(connection, inserted)

    assert gone == 0
    assert _count(connection, "a_first") == 0
    assert _count(connection, "z_last") == 0
    assert _count(connection, "app_state") == 1, "the seed was never the check's to remove"


@pytest.mark.parametrize("name", sorted(LEFT_BY))
def test_a_table_that_holds_rows_and_refuses_the_generated_row_on_its_own_constraint_is_left(
    connection: Connection, name: str
) -> None:
    table, statements, constraint = LEFT_BY[name]
    _run(connection, *statements)
    generator = _generator()

    inserted = generator.fill(connection, "0001", [f"public.{table}"])

    assert inserted == []
    assert generator.left == [Left("0001", f"public.{table}", "refused", constraint, None)]
    assert _count(connection, table) == 1, "nothing but the seed"


def test_a_left_table_among_others_does_not_poison_the_commit_of_the_fill(
    connection: Connection,
) -> None:
    """The deferred key refuses inside the table's own savepoint, so the tables around it still
    commit."""
    _, statements, _ = LEFT_BY["a primary key that is deferrable initially deferred"]
    _run(
        connection,
        "create table a_first (id integer primary key)",
        *statements,
        "create table z_last (id integer primary key)",
    )

    generator = _generator()
    inserted = generator.fill(
        connection, "0001", ["public.a_first", "public.app_state", "public.z_last"]
    )

    assert [entry.table for entry in inserted] == ["public.a_first", "public.z_last"]
    assert [entry.table for entry in generator.left] == ["public.app_state"]
    assert _count(connection, "a_first") == 1
    assert _count(connection, "z_last") == 1


@pytest.mark.parametrize(
    "name",
    [
        "a primary key and a check",
        "a business rule the generated value does not meet",
    ],
)
def test_the_same_refusal_on_a_table_that_holds_no_rows_raises_cannot_fill_naming_it(
    connection: Connection, name: str
) -> None:
    table, statements, constraint = LEFT_BY[name]
    _run(connection, *statements[:-1])
    generator = _generator()

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", [f"public.{table}"])

    assert caught.value.table == f"public.{table}"
    assert constraint in caught.value.reason, "the database's error"
    assert generator.left == []
    assert _count(connection, table) == 0


def test_a_table_the_walk_emptied_counts_as_holding_rows_and_says_which_revision_emptied_it(
    connection: Connection,
) -> None:
    _run(connection, *CHECK_SINGLETON, "truncate app_state")
    generator = _generator()
    generator.emptied[_oid(connection, "public.app_state")] = "0002"

    inserted = generator.fill(connection, "0003", ["public.app_state"])

    assert inserted == []
    assert generator.left == [Left("0003", "public.app_state", "refused", "only_one", "0002")]
    assert _count(connection, "app_state") == 0


def test_a_table_that_holds_rows_is_left_as_it_was_even_when_the_walk_emptied_it_before(
    connection: Connection,
) -> None:
    _run(connection, *CHECK_SINGLETON)
    generator = _generator()
    generator.emptied[_oid(connection, "public.app_state")] = "0002"

    generator.fill(connection, "0003", ["public.app_state"])

    assert generator.left == [Left("0003", "public.app_state", "refused", "only_one", None)]


def test_a_table_built_anew_under_the_name_of_an_emptied_one_is_not_counted_as_holding_rows(
    connection: Connection,
) -> None:
    """The record is by oid: the new table is another one."""
    _run(connection, *CHECK_SINGLETON, "truncate app_state")
    generator = _generator()
    generator.emptied[_oid(connection, "public.app_state")] = "0002"
    _run(
        connection,
        "drop table app_state",
        "create table app_state (id integer primary key, constraint only_one check (id = 1))",
    )

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0003", ["public.app_state"])

    assert caught.value.table == "public.app_state"
    assert generator.left == []


def test_each_fill_that_completes_appends_its_own_records_and_keeps_the_earlier_ones(
    connection: Connection,
) -> None:
    _run(connection, *CHECK_SINGLETON)
    generator = _generator()

    generator.fill(connection, "0001", ["public.app_state"])
    generator.fill(connection, "0002", ["public.app_state"])

    assert generator.left == [
        Left("0001", "public.app_state", "refused", "only_one", None),
        Left("0002", "public.app_state", "refused", "only_one", None),
    ]


# --- S3: every other refusal still fails ----------------------------------------------------------

REFUSALS = {
    "a domain's check": (
        (
            "create domain mail as text check (value ~ '@')",
            "create table contacts (id integer primary key, address mail)",
            "insert into contacts values (1, 'a@b')",
        ),
        "public.contacts",
        "public.contacts",
        "mail",
    ),
    "a domain's check named like a check of the table itself": (
        (
            "create domain orders_status as text constraint orders_status_check"
            " check (value = 'open')",
            "create table orders (id integer primary key, status orders_status not null,"
            " constraint orders_status_check check (id > 0))",
            "insert into orders values (1, 'open')",
        ),
        "public.orders",
        "public.orders",
        "orders_status_check",
    ),
    "a constraint of another table, reached by a trigger": (
        (
            "create table audit (id integer primary key, tag text constraint audit_tag_key unique)",
            "insert into audit values (1, 'x')",
            "create table items (id integer primary key)",
            "insert into items values (1)",
            "create function note() returns trigger language plpgsql as"
            " $$ begin insert into audit (id, tag) values (new.id + 5000000, 'x');"
            " return new; end $$",
            "create trigger note before insert on items for each row execute function note()",
        ),
        "public.items",
        "public.audit",
        "audit_tag_key",
    ),
    "a not-null violation": (
        (
            "create table notes (id integer primary key, body text not null)",
            "insert into notes values (1, 'seed')",
            "create function blank() returns trigger language plpgsql as"
            " $$ begin new.body := null; return new; end $$",
            "create trigger blank before insert on notes for each row execute function blank()",
        ),
        "public.notes",
        "public.notes",
        "null value",
    ),
    "a foreign key violation": (
        (
            "create table parents (id integer primary key)",
            "create table kids (id integer primary key, parent_id integer references parents (id))",
            "insert into parents values (1)",
            "insert into kids values (1, 1)",
            "create function stray() returns trigger language plpgsql as"
            " $$ begin new.parent_id := 987654321; return new; end $$",
            "create trigger stray before insert on kids for each row execute function stray()",
        ),
        "public.kids",
        "public.kids",
        "foreign key",
    ),
    "no partition for the row": (
        (
            "create table logs (id integer, kind text) partition by list (kind)",
            "create table logs_a partition of logs for values in ('a')",
            "insert into logs values (1, 'a')",
        ),
        "public.logs",
        "public.logs",
        "no partition",
    ),
    "any other error": (
        (
            "create table things (id integer primary key)",
            "insert into things values (1)",
            "create function nope() returns trigger language plpgsql as"
            " $$ begin raise exception 'no more things'; end $$",
            "create trigger nope before insert on things for each row execute function nope()",
        ),
        "public.things",
        "public.things",
        "no more things",
    ),
}


@pytest.mark.parametrize("name", sorted(REFUSALS))
def test_a_refusal_that_is_not_on_a_constraint_of_the_filled_table_still_fails_the_fill(
    connection: Connection, name: str
) -> None:
    statements, filled, named, text = REFUSALS[name]
    _run(connection, *statements)
    generator = _generator()

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", [filled])

    assert caught.value.table == named
    assert text in caught.value.reason
    assert generator.left == []
    assert _count(connection, filled) == 1, "the seed, and nothing the fill put in"


@pytest.mark.parametrize(
    "answer",
    [[{"id": 7}], [{"id": 1}]],
    ids=["a key the check does not allow", "a key the table already holds"],
)
def test_a_row_the_hook_gave_that_the_database_refuses_still_fails_though_the_table_holds_rows(
    connection: Connection, answer: Rows
) -> None:
    _run(connection, *CHECK_SINGLETON)
    generator = _generator(_answering({"public.app_state": answer}))

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", ["public.app_state"])

    assert caught.value.table == "public.app_state"
    assert generator.left == []
    assert _count(connection, "app_state") == 1


# --- S4: failures that are not refusals --------------------------------------------------------


def test_an_insert_that_returns_no_row_fails_though_the_table_holds_rows(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create table logs (id integer, msg text)",
        "create table logs_2026 () inherits (logs)",
        "create function route() returns trigger language plpgsql as"
        " $$ begin insert into logs_2026 values (new.*); return null; end $$",
        "create trigger route before insert on logs for each row execute function route()",
        "insert into logs_2026 values (1, 'seed')",
    )
    generator = _generator()

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", ["public.logs"])

    assert caught.value.table == "public.logs"
    assert generator.left == []


def _raises(error: str) -> RowsFor:
    def hook(revision: str, table: str, serial: int) -> Rows:
        raise ValueError(error)

    return hook


@pytest.mark.parametrize(
    "hook",
    [_raises("the hook is broken"), lambda revision, table, serial: ["not a mapping"]],
    ids=["a hook that raises", "rows that are not mappings"],
)
def test_a_hook_that_raises_or_gives_what_is_not_rows_fails_though_the_table_holds_rows(
    connection: Connection, hook: RowsFor
) -> None:
    _run(connection, *CHECK_SINGLETON)
    generator = _generator(hook)

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", ["public.app_state"])

    assert caught.value.table == "public.app_state"
    assert generator.left == []


def test_a_cycle_of_keys_that_may_not_be_null_fails_though_both_tables_hold_rows(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create table a (id integer primary key, b_id integer not null unique)",
        "create table b (id integer primary key, a_id integer not null unique)",
        "alter table a add foreign key (b_id) references b (id) deferrable initially deferred",
        "alter table b add foreign key (a_id) references a (id) deferrable initially deferred",
    )
    with connection.transaction():
        _run(
            connection,
            "set constraints all deferred",
            "insert into a values (1, 1)",
            "insert into b values (1, 1)",
        )
    generator = _generator()

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", ["public.a", "public.b"])

    assert caught.value.table in {"public.a", "public.b"}
    assert "cycle" in caught.value.reason
    assert generator.left == []


# --- S5: deferrable keys refuse inside the table's savepoint --------------------------------------

DEFERRABLE_ON_PARENT = (
    "create table gate (flag boolean not null, note text,"
    " constraint gate_flag unique (flag) deferrable initially deferred) partition by list (flag)",
    "create table gate_f partition of gate for values in (false)",
    "create table gate_t partition of gate for values in (true)",
    "insert into gate values (false)",
)
DEFERRABLE_TWO_LEVELS_DOWN = (
    "create table deep (flag boolean not null, note text) partition by list (flag)",
    "create table deep_f partition of deep for values in (false) partition by list (note)",
    "create table deep_f_all partition of deep_f default",
    "alter table deep_f_all add constraint deep_unique unique (flag) deferrable initially deferred",
    "insert into deep values (false, 'seed')",
)
NEEDS_QUOTING = (
    'create table quoted (flag boolean not null, constraint "Mixed.Case" unique (flag)'
    " deferrable initially deferred)",
    "insert into quoted values (false)",
)


@pytest.mark.parametrize(
    ("statements", "table", "constraint"),
    [
        (DEFERRABLE_ON_PARENT, "gate", "gate_f_flag_key"),
        (DEFERRABLE_TWO_LEVELS_DOWN, "deep", "deep_unique"),
        (NEEDS_QUOTING, "quoted", "Mixed.Case"),
    ],
    ids=["on the parent, so on every partition", "on a sub-partition", "a name that needs quoting"],
)
def test_a_deferrable_key_on_a_partitioned_table_or_with_a_quoted_name_leaves_the_table(
    connection: Connection, statements: tuple[str, ...], table: str, constraint: str
) -> None:
    _run(connection, *statements)
    generator = _generator()

    inserted = generator.fill(connection, "0001", [f"public.{table}"])

    assert inserted == []
    assert generator.left == [Left("0001", f"public.{table}", "refused", constraint, None)]
    assert _count(connection, table) == 1


def test_a_deferred_refusal_on_a_table_that_held_no_rows_raises_cannot_fill_naming_it(
    connection: Connection,
) -> None:
    """The hook gives two rows that collide on the deferred key; the table held none, so the
    refusal fails the fill, naming the table."""
    _run(
        connection,
        "create table flagged (flag boolean not null,"
        " constraint flagged_flag primary key (flag) deferrable initially deferred)",
    )
    generator = _generator(_answering({"public.flagged": [{}, {}]}))

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", ["public.flagged"])

    assert caught.value.table == "public.flagged"
    assert generator.left == []


def test_a_cycle_of_deferrable_foreign_keys_between_tables_with_deferrable_keys_still_fills(
    connection: Connection,
) -> None:
    pending = {
        "public.a": [{"id": 1, "uid": 1, "b_uid": 1}],
        "public.b": [{"id": 1, "uid": 1, "a_uid": 1}],
    }
    # PostgreSQL refuses a foreign key that references a deferrable unique or primary key, so
    # each table keeps a deferrable primary key of its own and offers an immediate unique
    # column for the other table to point at.
    _run(
        connection,
        "create table a (id integer primary key deferrable initially deferred,"
        " uid integer not null unique, b_uid integer not null)",
        "create table b (id integer primary key deferrable initially deferred,"
        " uid integer not null unique, a_uid integer not null)",
        "alter table a add foreign key (b_uid) references b (uid) deferrable initially deferred",
        "alter table b add foreign key (a_uid) references a (uid) deferrable initially deferred",
    )
    generator = _generator(_answering(pending))

    inserted = generator.fill(connection, "0001", ["public.a", "public.b"])

    assert [entry.table for entry in inserted] == ["public.a", "public.b"]
    assert generator.left == []
    assert (_count(connection, "a"), _count(connection, "b")) == (1, 1)


KITCHEN = (
    "create table kitchen (id integer primary key deferrable initially deferred,"
    " a integer, b integer, c integer,"
    " constraint k_a unique (a) deferrable initially immediate,"
    " constraint k_b unique (b),"
    " constraint k_c exclude using btree (c with =) deferrable,"
    " constraint k_check check (a > 0))"
)


def test_own_deferrable_keys_lists_the_deferrable_unique_primary_key_and_exclusion_constraints(
    connection: Connection,
) -> None:
    _run(connection, KITCHEN)

    found = _own_deferrable_keys(connection, "public.kitchen")

    assert sorted(found) == ['"public"."k_a"', '"public"."k_c"', '"public"."kitchen_pkey"']


@pytest.mark.parametrize(
    ("statements", "table", "expected"),
    [
        (
            DEFERRABLE_ON_PARENT,
            "gate",
            ['"public"."gate_f_flag_key"', '"public"."gate_flag"', '"public"."gate_t_flag_key"'],
        ),
        (DEFERRABLE_TWO_LEVELS_DOWN, "deep", ['"public"."deep_unique"']),
        (NEEDS_QUOTING, "quoted", ['"public"."Mixed.Case"']),
    ],
    ids=["a parent and its partitions", "one constraint two levels down", "a name needing quotes"],
)
def test_own_deferrable_keys_reads_the_partitions_and_quotes_every_name(
    connection: Connection, statements: tuple[str, ...], table: str, expected: list[str]
) -> None:
    _run(connection, *statements)

    assert sorted(_own_deferrable_keys(connection, f"public.{table}")) == expected


def test_own_deferrable_keys_qualifies_each_name_with_the_schema_of_its_table(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create schema other",
        'create table other.held (id integer, constraint "Held key" unique (id) deferrable)',
    )

    assert _own_deferrable_keys(connection, "other.held") == ['"other"."Held key"']


def test_own_deferrable_keys_is_empty_for_a_table_whose_keys_are_immediate(
    connection: Connection,
) -> None:
    _run(connection, "create table plain (id integer primary key, n integer unique)")

    assert _own_deferrable_keys(connection, "public.plain") == []


# --- S6: the hook's empty list -----------------------------------------------------------------


def test_a_hook_answer_of_no_rows_leaves_the_table_unfilled_and_the_fill_goes_on(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create table a_first (id integer primary key)",
        "create table roots (id integer primary key)",
        "create table z_last (id integer primary key)",
    )
    generator = _generator(_answering({"public.roots": []}))

    inserted = generator.fill(
        connection, "0001", ["public.a_first", "public.roots", "public.z_last"]
    )

    assert [entry.table for entry in inserted] == ["public.a_first", "public.z_last"]
    assert generator.left == [Left("0001", "public.roots", "hook", "", None)]
    assert _count(connection, "roots") == 0
    assert _count(connection, "a_first") == 1
    assert _count(connection, "z_last") == 1


def test_a_hook_answer_of_no_rows_for_a_table_that_holds_rows_leaves_it_as_it_is(
    connection: Connection,
) -> None:
    _run(connection, "create table roots (id integer primary key)", "insert into roots values (1)")
    generator = _generator(_answering({"public.roots": []}))

    generator.fill(connection, "0001", ["public.roots"])

    assert generator.left == [Left("0001", "public.roots", "hook", "", None)]
    assert _count(connection, "roots") == 1


def test_a_hook_that_answers_none_for_the_same_table_next_time_gets_a_row(
    connection: Connection,
) -> None:
    _run(connection, "create table roots (id integer primary key)")
    answers: dict[str, Rows] = {"public.roots": []}
    generator = _generator(_answering(answers))
    generator.fill(connection, "0001", ["public.roots"])

    answers.clear()
    inserted = generator.fill(connection, "0002", ["public.roots"])

    assert [entry.table for entry in inserted] == ["public.roots"]
    assert generator.left == [Left("0001", "public.roots", "hook", "", None)]
    assert _count(connection, "roots") == 1


def test_a_table_needed_again_in_one_fill_for_another_tables_key_is_asked_again_with_a_new_serial(
    connection: Connection,
) -> None:
    """``u`` takes two rows, each with its own ``t`` through a one-to-one key; the hook builds the
    rows of ``t`` from ``serial``, so a replayed answer would collide on its own key."""
    _run(
        connection,
        "create table t (id integer primary key, code text not null unique)",
        "create table u (id integer primary key, t_id integer not null unique references t (id))",
    )
    asked: list[tuple[str, int]] = []

    def hook(revision: str, table: str, serial: int) -> Rows:
        asked.append((table, serial))
        if table == "public.t":
            return [{"id": 100 + serial, "code": f"code-{serial}"}]
        if table == "public.u":
            return [{"id": 200 + serial}, {"id": 300 + serial}]
        return None

    generator = _generator(hook)

    generator.fill(connection, "0001", ["public.u"])

    assert generator.left == []
    assert (_count(connection, "t"), _count(connection, "u")) == (2, 2)
    serials = [serial for table, serial in asked if table == "public.t"]
    assert len(serials) == 2
    assert len(set(serials)) == 2, "each time t is needed again the hook gets a new serial"


def test_an_empty_list_for_a_table_holds_for_the_rest_of_the_fill_though_the_hook_would_now_answer(
    connection: Connection,
) -> None:
    """The hook gives no rows for ``z_parent`` the first time it is asked and ``None`` after: the
    first answer decides, so ``z_parent`` is left and its child names it."""
    _run(
        connection,
        "create table z_parent (id integer primary key)",
        "create table a_child (id integer primary key,"
        " parent_id integer not null unique references z_parent (id))",
        "insert into z_parent values (1)",
        "insert into a_child values (1, 1)",
    )
    asked: list[str] = []

    def hook(revision: str, table: str, serial: int) -> Rows:
        asked.append(table)
        return [] if table == "public.z_parent" and asked.count(table) == 1 else None

    generator = _generator(hook)

    inserted = generator.fill(connection, "0001", ["public.z_parent", "public.a_child"])

    assert inserted == []
    assert generator.left == [
        Left("0001", "public.z_parent", "hook", "", None),
        Left("0001", "public.a_child", "key", "public.z_parent", None),
    ]
    assert asked.count("public.z_parent") == 1, "it is not asked again in the same fill"
    assert (_count(connection, "z_parent"), _count(connection, "a_child")) == (1, 1)


def test_the_empty_list_of_one_fill_does_not_decide_the_next_fill_of_the_same_generator(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create table z_parent (id integer primary key)",
        "create table a_child (id integer primary key,"
        " parent_id integer not null unique references z_parent (id))",
        "insert into z_parent values (1)",
        "insert into a_child values (1, 1)",
    )
    answers: dict[str, Rows] = {"public.z_parent": []}
    generator = _generator(_answering(answers))
    generator.fill(connection, "0001", ["public.z_parent", "public.a_child"])

    answers.clear()
    inserted = generator.fill(connection, "0002", ["public.a_child"])

    assert [entry.table for entry in inserted] == ["public.z_parent", "public.a_child"]
    assert len(generator.left) == 2, "only the first fill left anything"


# --- S9: a table whose keys need a new row in a table that takes none ---------------------------

PROFILES = (
    *CHECK_SINGLETON,
    "create table app_state_profile (id integer primary key,"
    " state_id integer not null unique references app_state (id), bio text)",
    "insert into app_state_profile values (1, 1, 'seed')",
)
PROFILE = "public.app_state_profile"


def test_a_child_keyed_one_to_one_to_a_singleton_is_left_with_the_table_its_key_needs(
    connection: Connection,
) -> None:
    _run(connection, *PROFILES)
    generator = _generator()

    inserted = generator.fill(connection, "0001", ["public.app_state", PROFILE])

    assert inserted == []
    assert generator.left == [
        Left("0001", "public.app_state", "refused", "only_one", None),
        Left("0001", PROFILE, "key", "public.app_state", None),
    ]
    assert (_count(connection, "app_state"), _count(connection, "app_state_profile")) == (1, 1)


@pytest.mark.parametrize(
    "hook",
    [None, {"public.app_state": []}],
    ids=["no hook", "a hook that gives no rows for the parent"],
)
def test_the_parent_that_takes_no_row_gets_no_record_when_it_is_not_among_the_tables_filled(
    connection: Connection, hook: dict[str, Rows] | None
) -> None:
    _run(connection, *PROFILES)
    generator = _generator(_answering(hook) if hook is not None else None)

    generator.fill(connection, "0001", [PROFILE])

    assert generator.left == [Left("0001", PROFILE, "key", "public.app_state", None)]
    assert _count(connection, "app_state") == 1


def _emptied_parent_and_new_child(connection: Connection) -> None:
    """``app_state`` holds no rows, as the walk's second cleanup stage left it; its profile is new
    and holds none either."""
    _run(
        connection,
        *CHECK_SINGLETON,
        "truncate app_state",
        "create table app_state_profile (id integer primary key,"
        " state_id integer not null unique references app_state (id))",
    )


def test_a_child_that_holds_no_rows_is_left_when_the_walk_emptied_the_table_its_key_needs(
    connection: Connection,
) -> None:
    """The parent holds no rows only because the walk emptied it, and refuses the check's row, so
    it takes none; the child holds no rows, but the cause is the walk's own cleanup."""
    _emptied_parent_and_new_child(connection)
    generator = _generator()
    generator.emptied[_oid(connection, "public.app_state")] = "0002"

    inserted = generator.fill(connection, "0003", [PROFILE])

    assert inserted == []
    assert generator.left == [Left("0003", PROFILE, "key", "public.app_state", None, "0002")]
    assert (_count(connection, "app_state"), _count(connection, "app_state_profile")) == (0, 0)


def test_the_same_child_is_left_with_both_emptyings_when_the_walk_emptied_it_too(
    connection: Connection,
) -> None:
    _emptied_parent_and_new_child(connection)
    generator = _generator()
    generator.emptied[_oid(connection, "public.app_state")] = "0001"
    generator.emptied[_oid(connection, "public.app_state_profile")] = "0002"

    generator.fill(connection, "0003", [PROFILE])

    assert generator.left == [Left("0003", PROFILE, "key", "public.app_state", "0002", "0001")]


def test_a_child_that_holds_no_rows_fails_when_its_parent_is_empty_for_a_reason_of_the_chain(
    connection: Connection,
) -> None:
    """The parent is empty, no cleanup of the walk emptied it, and it refuses the check's row: that
    refusal is on a table that holds no rows, which fails naming the parent (S3)."""
    _emptied_parent_and_new_child(connection)
    generator = _generator()

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0003", [PROFILE])

    assert caught.value.table == "public.app_state"
    assert generator.left == []


def test_a_child_that_holds_no_rows_fails_when_the_hook_gave_no_rows_for_its_emptied_parent(
    connection: Connection,
) -> None:
    """The walk emptied the parent, but the hook answered an empty list for it: the chain itself
    declines the parent's row, so the child that holds no rows still fails naming the child."""
    _emptied_parent_and_new_child(connection)
    generator = _generator(_answering({"public.app_state": []}))
    generator.emptied[_oid(connection, "public.app_state")] = "0002"

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0003", [PROFILE])

    assert caught.value.table == PROFILE
    assert "public.app_state" in caught.value.reason
    assert "no new row" in caught.value.reason
    assert generator.left == []


def test_rows_the_hook_gave_for_a_child_whose_key_still_needs_a_new_row_fail_the_fill(
    connection: Connection,
) -> None:
    _run(connection, *PROFILES)
    generator = _generator(_answering({PROFILE: [{"bio": "from the hook"}]}))

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", ["public.app_state", PROFILE])

    assert caught.value.table == PROFILE
    assert "public.app_state" in caught.value.reason
    assert "no new row" in caught.value.reason
    assert generator.left == []
    assert (_count(connection, "app_state"), _count(connection, "app_state_profile")) == (1, 1)


def test_the_failure_for_a_child_names_the_refusal_at_the_parent_and_advises_rows_that_point_at_it(
    connection: Connection,
) -> None:
    """The parent holds a row and refused the check's: the product can give the child rows that
    point at what the parent holds, or answer an empty list for the child."""
    _run(connection, *PROFILES)
    generator = _generator(_answering({PROFILE: [{"bio": "from the hook"}]}))

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0001", ["public.app_state", PROFILE])

    reason = caught.value.reason
    assert "refused the check's row there on only_one" in reason
    assert re.search(r"point at rows public\.app_state already holds", reason), reason
    assert f"answer [] for {PROFILE}" in reason


def test_the_failure_for_a_child_names_the_hooks_empty_list_and_advises_an_empty_list_for_the_child(
    connection: Connection,
) -> None:
    """The parent holds no rows and the hook gave none for it: there is nothing to point at, so
    the one advice is to answer an empty list for the child."""
    generator = _emptied_child(connection, emptied=False)

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0003", ["public.entries"])

    reason = caught.value.reason
    assert "the hook pytest_suite_migration_rows gave no rows for it" in reason
    assert "answer [] for public.entries" in reason
    assert "already holds" not in reason, "the parent holds no rows to point at"


def test_a_child_whose_key_can_use_an_existing_row_of_the_singleton_takes_it(
    connection: Connection,
) -> None:
    _run(
        connection,
        *CHECK_SINGLETON,
        "create table notes (id integer primary key,"
        " state_id integer not null references app_state (id))",
        "insert into notes values (1, 1)",
    )
    generator = _generator()

    inserted = generator.fill(connection, "0001", ["public.notes"])

    assert [entry.table for entry in inserted] == ["public.notes"]
    assert generator.left == []
    assert _count(connection, "notes") == 2
    assert _count(connection, "app_state") == 1


CHAIN = (
    "create table v_state (id integer primary key, constraint v_only_one check (id = 1))",
    "insert into v_state values (1)",
    "create table u_mid (id integer primary key,"
    " v_id integer not null unique references v_state (id))",
    "insert into u_mid values (1, 1)",
    "create table t_leaf (id integer primary key,"
    " u_id integer not null unique references u_mid (id))",
    "insert into t_leaf values (1, 1)",
)


def test_a_chain_of_keys_ends_at_the_table_that_takes_no_row_and_the_ones_between_get_no_record(
    connection: Connection,
) -> None:
    _run(connection, *CHAIN)
    generator = _generator()

    generator.fill(connection, "0001", ["public.v_state", "public.u_mid", "public.t_leaf"])

    assert generator.left == [
        Left("0001", "public.v_state", "refused", "v_only_one", None),
        Left("0001", "public.u_mid", "key", "public.v_state", None),
        Left("0001", "public.t_leaf", "key", "public.v_state", None),
    ]
    assert [_count(connection, name) for name in ("v_state", "u_mid", "t_leaf")] == [1, 1, 1]


def test_the_chain_of_the_leaf_alone_names_the_end_of_the_chain_and_adds_nothing_on_the_way(
    connection: Connection,
) -> None:
    _run(connection, *CHAIN)
    generator = _generator()

    generator.fill(connection, "0001", ["public.t_leaf"])

    assert generator.left == [Left("0001", "public.t_leaf", "key", "public.v_state", None)]
    assert [_count(connection, name) for name in ("v_state", "u_mid", "t_leaf")] == [1, 1, 1]


TWO_KEYS = (
    "create table v1 (id integer primary key, constraint v1_only check (id = 1))",
    "create table v2 (id integer primary key, constraint v2_only check (id = 1))",
    "insert into v1 values (1)",
    "insert into v2 values (1)",
    # The columns and the constraints are made b first; their names sort a first.
    "create table t (id integer primary key,"
    " b_id integer not null unique constraint t_b_fkey references v1 (id),"
    " a_id integer not null unique constraint t_a_fkey references v2 (id))",
    "insert into t values (1, 1, 1)",
)


def test_a_table_with_keys_to_two_tables_that_take_no_row_names_the_first_by_constraint_name(
    connection: Connection,
) -> None:
    _run(connection, *TWO_KEYS)
    generator = _generator()

    generator.fill(connection, "0001", ["public.t"])

    assert generator.left == [Left("0001", "public.t", "key", "public.v2", None)]


def test_a_row_put_into_a_referenced_table_for_a_table_that_is_then_refused_disappears(
    connection: Connection,
) -> None:
    """``badges`` needs a new owner for its one-to-one key, which goes in first, and then its own
    row is refused on ``badges_tag_key``: the savepoint takes the owner with it."""
    _run(
        connection,
        "create table owners (id integer primary key, name text)",
        "create table badges (id integer primary key,"
        " owner_id integer not null unique references owners (id),"
        " tag boolean constraint badges_tag_key unique)",
        "insert into owners values (1, 'x')",
        "insert into badges values (1, 1, false)",
    )
    generator = _generator()

    inserted = generator.fill(connection, "0001", ["public.badges"])

    assert inserted == []
    assert generator.left == [Left("0001", "public.badges", "refused", "badges_tag_key", None)]
    assert _count(connection, "owners") == 1, "the owner put in for the refused row is gone"
    assert _count(connection, "badges") == 1
    assert delete_inserted(connection, inserted) == 0


def _emptied_child(connection: Connection, emptied: bool) -> RowGenerator:
    """``catalog`` and ``entries`` are both empty, as the walk's second cleanup stage leaves a
    parent and the child pointing at it; the hook gives no rows for ``catalog``."""
    _run(
        connection,
        "create table catalog (id integer primary key)",
        "create table entries (id integer primary key,"
        " catalog_id integer not null unique references catalog (id))",
    )
    generator = _generator(_answering({"public.catalog": []}))
    if emptied:
        generator.emptied[_oid(connection, "public.entries")] = "0002"
    return generator


def test_an_emptied_child_whose_key_needs_a_row_in_a_table_that_takes_none_is_left(
    connection: Connection,
) -> None:
    generator = _emptied_child(connection, emptied=True)

    generator.fill(connection, "0003", ["public.entries"])

    assert generator.left == [
        Left("0003", "public.entries", "key", "public.catalog", "0002"),
    ]


def test_the_same_child_that_holds_no_rows_and_was_never_emptied_fails_naming_it(
    connection: Connection,
) -> None:
    generator = _emptied_child(connection, emptied=False)

    with pytest.raises(CannotFill) as caught:
        generator.fill(connection, "0003", ["public.entries"])

    assert caught.value.table == "public.entries"
    assert "public.catalog" in caught.value.reason
    assert generator.left == []


def test_a_parent_the_hook_gave_no_rows_for_at_its_own_turn_is_left_and_its_child_names_it(
    connection: Connection,
) -> None:
    _run(
        connection,
        "create table catalog (id integer primary key)",
        "create table entries (id integer primary key,"
        " catalog_id integer not null unique references catalog (id))",
        "insert into catalog values (1)",
        "insert into entries values (1, 1)",
    )
    generator = _generator(_answering({"public.catalog": []}))

    generator.fill(connection, "0001", ["public.catalog", "public.entries"])

    assert generator.left == [
        Left("0001", "public.catalog", "hook", "", None),
        Left("0001", "public.entries", "key", "public.catalog", None),
    ]
