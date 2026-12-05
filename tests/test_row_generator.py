"""The row generator and the cleanups of a fill, against a live database.

Criteria 21, 24, 26 and 27 at the level of the generator: which tables it fills and in what order,
what it records of the rows it put in, how the hook overrides it, what it removes again, and how it
fails. Whole chains through ``stairway`` are in ``test_stairway_rows``; here each case is one table
or two, so a failure names the rule that broke.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import cast

import psycopg
import pytest

from suite_policy.database import DatabaseUrl
from suite_policy.row_generator import (
    CannotFill,
    Inserted,
    Left,
    RowGenerator,
    RowsFor,
    RowsMoved,
    delete_inserted,
    empty_tables,
)
from suite_policy.schema_snapshot import read_schema

pytestmark = pytest.mark.integration

VERSIONS = "public.alembic_version"
Rows = Sequence[Mapping[str, object]] | None


@pytest.fixture
def connection(scratch: DatabaseUrl) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with psycopg.connect(scratch.libpq, autocommit=True) as opened:
        yield opened


def _generator(rows_for: RowsFor | None = None) -> RowGenerator:
    return RowGenerator(rows_for or (lambda revision, table, serial: None), VERSIONS)


def _run(connection: psycopg.Connection[tuple[object, ...]], *statements: str) -> None:
    for statement in statements:
        connection.execute(statement)


def _rows(url: DatabaseUrl, query: str) -> list[tuple[object, ...]]:
    """Read through a connection of its own: what a fill committed, not what its connection saw."""
    with psycopg.connect(url.libpq) as other:
        return other.execute(query).fetchall()


def _count(url: DatabaseUrl, table: str) -> int:
    (row,) = _rows(url, f"select count(*) from {table}")
    return int(str(row[0]))


def _to_fill(
    connection: psycopg.Connection[tuple[object, ...]],
    before: Mapping[str, str],
    generator: RowGenerator | None = None,
) -> list[str]:
    return (generator or _generator()).tables_to_fill(
        connection, before, read_schema(connection, VERSIONS)
    )


# --- which tables, in which order -----------------------------------------------------------------


def test_a_table_created_since_is_filled_even_when_it_holds_rows(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    before = read_schema(connection, VERSIONS)
    _run(
        connection,
        "create table fresh (id integer)",
        "insert into fresh values (1)",
    )

    assert _to_fill(connection, before) == ["public.fresh"]


def test_an_unchanged_table_with_rows_is_left_alone_and_an_empty_one_is_filled(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    _run(
        connection,
        "create table old (id integer)",
        "insert into old values (1)",
        "create table hollow (id integer)",
    )
    before = read_schema(connection, VERSIONS)

    assert _to_fill(connection, before) == ["public.hollow"]


def test_a_renewed_table_is_filled_though_its_schema_did_not_change(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    """Built anew under the name it had (copied, swapped, renamed), it is a table the revision
    created even when it reads the same."""
    _run(
        connection,
        "create table old (id integer)",
        "insert into old values (1)",
        "create table steady (id integer)",
        "insert into steady values (1)",
    )
    before = read_schema(connection, VERSIONS)
    current = read_schema(connection, VERSIONS)

    assert _generator().tables_to_fill(connection, before, current) == []
    assert _generator().tables_to_fill(connection, before, current, renewed=["public.old"]) == [
        "public.old"
    ]


CHANGES = {
    "a column added": "alter table old add column extra text",
    "a column retyped": "alter table old alter column id type bigint",
    "a constraint added": "alter table old add constraint id_positive check (id > 0)",
    "an index added": "create index old_id on old (id)",
    "a trigger added": (
        "create function touch() returns trigger language plpgsql as 'begin return new; end';"
        " create trigger old_touch before insert on old for each row execute function touch()"
    ),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_a_table_changed_in_any_column_constraint_index_or_trigger_is_filled(
    connection: psycopg.Connection[tuple[object, ...]], change: str
) -> None:
    _run(connection, "create table old (id integer)", "insert into old values (1)")
    _run(connection, "create table steady (id integer)", "insert into steady values (1)")
    before = read_schema(connection, VERSIONS)
    _run(connection, CHANGES[change])

    assert _to_fill(connection, before) == ["public.old"]


def test_the_version_table_is_never_filled_wherever_it_is(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    before = read_schema(connection, VERSIONS)
    _run(connection, "create table alembic_version (version_num varchar(32) primary key)")
    _run(connection, "create table real_one (id integer)")

    assert _to_fill(connection, before) == ["public.real_one"]


def test_a_custom_version_table_is_never_filled(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    _run(connection, "create schema meta")
    generator = RowGenerator(lambda revision, table, serial: None, "meta.schema_history")
    before = read_schema(connection, "meta.schema_history")
    _run(connection, "create table meta.schema_history (version_num varchar(32) primary key)")
    _run(connection, "create table real_one (id integer)")

    found = generator.tables_to_fill(
        connection, before, read_schema(connection, "meta.schema_history")
    )

    assert found == ["public.real_one"]


def test_a_partitioned_table_is_filled_by_its_parent_and_its_partitions_are_not(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    before = read_schema(connection, VERSIONS)
    _run(
        connection,
        "create table events (id integer, kind integer) partition by hash (id)",
        "create table events_0 partition of events for values with (modulus 2, remainder 0)",
        "create table events_1 partition of events for values with (modulus 2, remainder 1)",
    )

    assert _to_fill(connection, before) == ["public.events"]


def test_tables_come_in_the_order_their_foreign_keys_point_whatever_their_names(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    before = read_schema(connection, VERSIONS)
    _run(
        connection,
        "create table z_root (id integer primary key)",
        "create table m_middle (id integer primary key, root integer references z_root (id))",
        "create table a_leaf (id integer primary key, middle integer references m_middle (id))",
        "create table b_alone (id integer)",
    )

    found = _to_fill(connection, before)

    assert sorted(found) == ["public.a_leaf", "public.b_alone", "public.m_middle", "public.z_root"]
    assert found.index("public.z_root") < found.index("public.m_middle")
    assert found.index("public.m_middle") < found.index("public.a_leaf")


def test_a_table_pointing_at_itself_is_listed_once(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    before = read_schema(connection, VERSIONS)
    _run(
        connection,
        "create table nodes (id integer primary key, parent integer references nodes (id))",
    )

    assert _to_fill(connection, before) == ["public.nodes"]


# --- one fill -------------------------------------------------------------------------------------


def test_fill_puts_a_row_into_each_table_and_commits_it(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table roots (id integer primary key, name text not null)",
        "create table leaves (id integer primary key, root integer not null references roots (id))",
    )

    inserted = _generator().fill(connection, "0001", ["public.roots", "public.leaves"])

    assert [entry.table for entry in inserted] == ["public.roots", "public.leaves"]
    assert _count(scratch, "roots") == 1
    assert _count(scratch, "leaves") == 1
    assert _rows(scratch, "select count(*) from leaves join roots on roots.id = leaves.root") == [
        (1,)
    ]


def test_fill_records_each_row_by_its_relation_and_a_ctid_that_finds_it(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    _run(connection, "create table roots (id integer primary key, name text)")

    (inserted,) = _generator().fill(connection, "0001", ["public.roots"])

    assert isinstance(inserted, Inserted)
    assert len(inserted.rows) == 1
    ((relation, ctid),) = inserted.rows
    assert relation == "public.roots"
    found = connection.execute(
        f"select count(*) from {relation} where ctid = %s::tid", (ctid,)
    ).fetchone()
    assert found is not None
    assert found[0] == 1


def test_fill_of_a_partitioned_table_records_the_partition_that_holds_the_row(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table events (id integer, kind integer) partition by hash (id)",
        "create table events_0 partition of events for values with (modulus 2, remainder 0)",
        "create table events_1 partition of events for values with (modulus 2, remainder 1)",
    )

    (inserted,) = _generator().fill(connection, "0001", ["public.events"])

    assert inserted.table == "public.events"
    ((relation, ctid),) = inserted.rows
    assert relation in {"public.events_0", "public.events_1"}
    assert _rows(scratch, f"select count(*) from {relation} where ctid = '{ctid}'::tid") == [(1,)]
    assert _count(scratch, "events") == 1


def test_fill_gives_every_nullable_column_a_value_except_a_self_reference(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table nodes (id integer primary key, label text, weight numeric,"
        " parent integer references nodes (id))",
    )

    _generator().fill(connection, "0001", ["public.nodes"])

    assert _rows(
        scratch, "select label is not null, weight is not null, parent is null from nodes"
    ) == [(True, True, True)]


def test_fill_leaves_identity_generated_and_sequence_columns_to_the_database(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table mixed (a integer generated always as identity primary key,"
        " b integer generated by default as identity, c serial, d integer,"
        " e integer generated always as (d + 1) stored)",
    )
    generator = _generator()

    generator.fill(connection, "0001", ["public.mixed"])
    _run(connection, "delete from mixed")
    generator.fill(connection, "0002", ["public.mixed"])

    rows = _rows(scratch, "select a, b, c, d, e from mixed")
    assert rows == [(2, 2, 2, rows[0][3], int(str(rows[0][3])) + 1)]


def test_fill_gives_values_that_never_repeat_across_fills_of_one_generator(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection, "create table keyed (id integer primary key, code text unique, ref uuid unique)"
    )
    generator = _generator()
    seen: set[tuple[object, ...]] = set()

    for revision in ("0001", "0002", "0003"):
        generator.fill(connection, revision, ["public.keyed"])
        seen.update(_rows(scratch, "select id, code, ref from keyed"))
        _run(connection, "delete from keyed")

    assert len(seen) == 3
    assert len({row[0] for row in seen}) == 3
    assert len({row[1] for row in seen}) == 3
    assert len({row[2] for row in seen}) == 3


def test_fill_of_a_table_the_database_refuses_raises_cannot_fill_naming_it_and_the_error(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    _run(
        connection,
        "create table codes (id integer, code text constraint code_is_ok check (code = 'ok'))",
    )

    with pytest.raises(CannotFill) as caught:
        _generator().fill(connection, "0001", ["public.codes"])

    assert caught.value.table == "public.codes"
    assert "code_is_ok" in caught.value.reason
    assert "public.codes" in str(caught.value)


def test_a_fill_that_fails_leaves_the_tables_before_the_failing_one_empty(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table fine (id integer primary key)",
        "create table codes (id integer, code text constraint code_is_ok check (code = 'ok'))",
    )

    with pytest.raises(CannotFill):
        _generator().fill(connection, "0001", ["public.fine", "public.codes"])

    assert _count(scratch, "fine") == 0
    assert _count(scratch, "codes") == 0


def test_a_cycle_of_non_null_keys_nobody_closes_cannot_be_filled(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    _run(
        connection,
        "create table a (id integer primary key, b_id integer not null)",
        "create table b (id integer primary key, a_id integer not null references a (id))",
        "alter table a add foreign key (b_id) references b (id)",
    )

    with pytest.raises(CannotFill) as caught:
        _generator().fill(connection, "0001", ["public.a", "public.b"])

    assert caught.value.table in {"public.a", "public.b"}


def test_generated_numbers_start_above_the_small_keys_a_product_seeds(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """Lookup tables get explicit keys 1, 2, …; a generated key must not collide with them."""
    _run(
        connection,
        "create table counted (id integer primary key, big bigint, small smallint, plain integer)",
    )

    _generator().fill(connection, "0001", ["public.counted"])

    ((identifier, big, small, plain),) = _rows(scratch, "select id, big, small, plain from counted")
    assert min(int(str(identifier)), int(str(big)), int(str(plain))) >= 1_000_000
    assert int(str(small)) >= 10_000


def test_smallint_values_never_overflow_however_long_the_walk(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    """The counter is shared by every column and every fill, so a long chain of tables with
    narrow columns takes it past the largest smallint: the values wrap round, not overflow."""
    columns = ", ".join(f"s{number} smallint" for number in range(60))
    _run(connection, f"create table narrow (id integer primary key, {columns})")
    generator = _generator()

    for fill in range(800):
        generator.fill(connection, f"{fill:04d}", ["public.narrow"])
        _run(connection, "delete from narrow")

    generator.fill(connection, "last", ["public.narrow"])
    (count,) = connection.execute("select count(*) from narrow").fetchone() or (0,)
    assert count == 1


# --- the hook -------------------------------------------------------------------------------------


def test_the_hook_is_asked_once_per_table_per_fill_with_the_revision_and_a_new_serial(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    asked: list[tuple[str, str, int]] = []

    def hook(revision: str, table: str, serial: int) -> Rows:
        asked.append((revision, table, serial))
        return None

    _run(
        connection,
        "create table roots (id integer primary key)",
        "create table leaves (id integer primary key, root integer references roots (id))",
    )
    generator = _generator(hook)

    generator.fill(connection, "0001", ["public.roots", "public.leaves"])
    _run(connection, "delete from leaves", "delete from roots")
    generator.fill(connection, "0002", ["public.roots", "public.leaves"])

    assert [(revision, table) for revision, table, _ in asked] == [
        ("0001", "public.roots"),
        ("0001", "public.leaves"),
        ("0002", "public.roots"),
        ("0002", "public.leaves"),
    ]
    serials = [serial for _, _, serial in asked]
    assert len(set(serials)) == 4, "every answer is a new one, so a unique key can be built from it"


def test_the_rows_of_the_hook_fill_the_table_and_override_only_the_columns_they_name(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    def hook(revision: str, table: str, serial: int) -> Rows:
        return [{"name": "given", "age": "41"}] if table == "public.people" else None

    _run(
        connection,
        "create table people (id integer primary key, name text, age integer, note text)",
        "create table pets (id integer primary key, name text)",
    )

    _generator(hook).fill(connection, "0001", ["public.people", "public.pets"])

    people = _rows(scratch, "select name, age, note is not null, id is not null from people")
    assert people == [("given", 41, True, True)]
    pets = _rows(scratch, "select name from pets")
    assert len(pets) == 1
    assert pets[0][0] != "given"


def test_the_hook_may_give_several_rows_and_all_are_recorded(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    def hook(revision: str, table: str, serial: int) -> Rows:
        return [{"code": f"a{serial}"}, {"code": f"b{serial}"}, {"code": f"c{serial}"}]

    _run(connection, "create table codes (id integer primary key, code text unique)")

    (inserted,) = _generator(hook).fill(connection, "0001", ["public.codes"])

    assert _count(scratch, "codes") == 3
    assert len(inserted.rows) == 3


def test_a_hook_that_answers_none_leaves_the_table_to_the_generator(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(connection, "create table roots (id integer primary key, name text)")

    _generator(lambda revision, table, serial: None).fill(connection, "0001", ["public.roots"])

    assert _count(scratch, "roots") == 1


def test_a_hook_that_answers_with_no_rows_leaves_the_table_empty_and_the_fill_goes_on(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """An empty list says "put no row here": nothing is inserted or recorded, the fill does not
    fail, and the table is named in ``RowGenerator.left``. Before 0.8.1 it raised."""
    _run(connection, "create table roots (id integer primary key)")
    generator = _generator(lambda revision, table, serial: [])

    inserted = generator.fill(connection, "0001", ["public.roots"])

    assert inserted == []
    assert generator.left == [Left("0001", "public.roots", "hook", "", None)]
    assert _count(scratch, "roots") == 0


def test_a_hook_that_closes_a_cycle_of_deferrable_keys_lets_it_be_filled(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    pending = {
        "public.a": [{"id": 1, "b_id": 1}],
        "public.b": [{"id": 1, "a_id": 1}],
    }
    _run(
        connection,
        "create table a (id integer primary key, b_id integer not null)",
        "create table b (id integer primary key, a_id integer not null)",
        "alter table a add foreign key (b_id) references b (id) deferrable initially deferred",
        "alter table b add foreign key (a_id) references a (id) deferrable initially deferred",
    )

    _generator(lambda revision, table, serial: pending.get(table)).fill(
        connection, "0001", ["public.a", "public.b"]
    )

    assert _count(scratch, "a") == 1
    assert _count(scratch, "b") == 1


@pytest.mark.parametrize(
    "answer",
    [
        lambda: (_ for _ in ()).throw(ValueError("the hook is broken")),
        lambda: ["not a mapping"],
        lambda: [{"no_such_column": 1}],
    ],
    ids=["an exception", "rows that are not mappings", "a column the table does not have"],
)
def test_a_hook_that_raises_or_gives_what_is_not_rows_fails_the_fill_naming_the_table(
    scratch: DatabaseUrl,
    connection: psycopg.Connection[tuple[object, ...]],
    answer: Callable[[], Rows],
) -> None:
    _run(connection, "create table roots (id integer primary key, name text)")

    with pytest.raises(CannotFill, match="roots") as raised:
        _generator(lambda revision, table, serial: answer()).fill(
            connection, "0001", ["public.roots"]
        )

    assert raised.value.table == "public.roots"
    assert _count(scratch, "roots") == 0


def test_a_hook_that_answers_with_a_number_fails_the_fill_naming_the_table(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(connection, "create table roots (id integer primary key, name text)")

    with pytest.raises(CannotFill, match="roots") as raised:
        _generator(lambda revision, table, serial: cast(Rows, 5)).fill(
            connection, "0001", ["public.roots"]
        )

    assert raised.value.table == "public.roots"
    assert _count(scratch, "roots") == 0


def test_an_insert_that_returns_no_row_fails_the_fill_naming_the_table(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    """A trigger routes the row to an inheriting table and returns NULL: nothing came back to
    find the row by, so it could not be removed again."""
    _run(
        connection,
        "create table logs (id integer, msg text)",
        "create table logs_2026 () inherits (logs)",
        "create function route() returns trigger language plpgsql as"
        " $$ begin insert into logs_2026 values (new.*); return null; end $$",
        "create trigger route before insert on logs for each row execute function route()",
    )

    with pytest.raises(CannotFill, match="logs") as raised:
        _generator().fill(connection, "0001", ["public.logs"])

    assert raised.value.table == "public.logs"


@pytest.mark.parametrize("column_type", ["jsonb", "json"])
def test_a_mapping_the_hook_gives_for_a_json_column_is_sent_as_json(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]], column_type: str
) -> None:
    _run(connection, f"create table docs (id integer primary key, payload {column_type})")
    document = {"name": "given", "tags": ["a", "b"], "nested": {"n": 1}}

    _generator(lambda revision, table, serial: [{"payload": document}]).fill(
        connection, "0001", ["public.docs"]
    )

    ((payload,),) = _rows(scratch, "select payload from docs")
    assert payload == document


# --- a one-to-one key -----------------------------------------------------------------------------

ONE_TO_ONE = (
    "create table users (id integer primary key, name text)",
    "create table profiles (id integer primary key, user_id integer not null unique"
    " references users (id))",
)


def test_a_one_to_one_table_takes_a_free_parent_and_adds_one_when_none_is_free(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(connection, *ONE_TO_ONE)
    generator = _generator()
    generator.fill(connection, "0001", ["public.users", "public.profiles"])
    assert (_count(scratch, "users"), _count(scratch, "profiles")) == (1, 1)

    _run(connection, "delete from profiles")
    generator.fill(connection, "0002", ["public.profiles"])
    assert (_count(scratch, "users"), _count(scratch, "profiles")) == (1, 1), "the free parent"

    generator.fill(connection, "0003", ["public.profiles"])
    assert (_count(scratch, "users"), _count(scratch, "profiles")) == (2, 2), "a parent was added"


def test_the_parent_added_for_a_one_to_one_table_is_recorded_so_cleanup_removes_it(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(connection, *ONE_TO_ONE)
    generator = _generator()
    generator.fill(connection, "0001", ["public.users", "public.profiles"])

    inserted = generator.fill(connection, "0002", ["public.profiles"])
    assert _count(scratch, "users") == 2
    delete_inserted(connection, inserted)

    assert (_count(scratch, "users"), _count(scratch, "profiles")) == (1, 1)


# --- delete_inserted ------------------------------------------------------------------------------


def test_delete_inserted_removes_what_the_fill_put_in_and_nothing_else(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table roots (id integer primary key, name text)",
        "insert into roots values (100, 'before')",
    )
    inserted = _generator().fill(connection, "0001", ["public.roots"])
    assert _count(scratch, "roots") == 2

    delete_inserted(connection, inserted)

    assert _rows(scratch, "select id, name from roots") == [(100, "before")]


def test_delete_inserted_removes_rows_from_the_partitions_that_hold_them(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table events (id integer, kind integer) partition by hash (id)",
        "create table events_0 partition of events for values with (modulus 2, remainder 0)",
        "create table events_1 partition of events for values with (modulus 2, remainder 1)",
    )
    inserted = _generator().fill(connection, "0001", ["public.events"])

    delete_inserted(connection, inserted)

    assert _count(scratch, "events") == 0


def test_delete_inserted_removes_both_sides_of_a_cycle_of_deferrable_keys(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    pending = {"public.a": [{"id": 1, "b_id": 1}], "public.b": [{"id": 1, "a_id": 1}]}
    _run(
        connection,
        "create table a (id integer primary key, b_id integer not null)",
        "create table b (id integer primary key, a_id integer not null)",
        "alter table a add foreign key (b_id) references b (id) deferrable initially immediate",
        "alter table b add foreign key (a_id) references a (id) deferrable initially immediate",
    )
    inserted = _generator(lambda revision, table, serial: pending.get(table)).fill(
        connection, "0001", ["public.a", "public.b"]
    )

    delete_inserted(connection, inserted)

    assert _count(scratch, "a") == 0
    assert _count(scratch, "b") == 0


def test_delete_inserted_counts_a_keyed_row_the_product_deleted_as_gone(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """The key finds nothing: the product's own trigger or key removed the row, which is no
    failure, and the count says how many were already gone."""
    _run(connection, "create table roots (id integer primary key, name text)")
    inserted = _generator().fill(connection, "0001", ["public.roots"])
    _run(connection, "delete from roots")

    gone = delete_inserted(connection, inserted)

    assert gone == 1
    assert _count(scratch, "roots") == 0


def test_delete_inserted_finds_a_keyed_row_the_product_rewrote_by_its_key(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """An update writes a new version of the row at another address; the key still finds it."""
    _run(connection, "create table roots (id integer primary key, name text)")
    inserted = _generator().fill(connection, "0001", ["public.roots"])
    _run(connection, "update roots set name = name || '!'")

    gone = delete_inserted(connection, inserted)

    assert gone == 0
    assert _count(scratch, "roots") == 0


def test_delete_inserted_counts_only_the_rows_that_are_gone(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(connection, "create table codes (id integer primary key, code text)")
    rows = [{"id": 501}, {"id": 502}, {"id": 503}]
    inserted = _generator(lambda revision, table, serial: rows).fill(
        connection, "0001", ["public.codes"]
    )
    _run(connection, "delete from codes where id = 502")

    gone = delete_inserted(connection, inserted)

    assert gone == 1
    assert _count(scratch, "codes") == 0


def test_delete_inserted_removes_both_rows_when_deleting_the_parent_rewrites_the_child(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """A trigger on the parent's delete sets the child's nullable key to NULL, which writes the
    child's row anew; both rows are still found by their keys and nothing is reported missing."""
    _run(
        connection,
        "create table parents (id integer primary key)",
        "create table children (id integer primary key, parent_id integer references parents (id))",
        "create function detach() returns trigger language plpgsql as"
        " $$ begin update children set parent_id = null where parent_id = old.id;"
        " return old; end $$",
        "create trigger detach before delete on parents for each row execute function detach()",
    )
    inserted = _generator().fill(connection, "0001", ["public.parents", "public.children"])
    assert _rows(scratch, "select count(*) from children where parent_id is not null") == [(1,)]

    gone = delete_inserted(connection, inserted)

    assert gone == 0
    assert _count(scratch, "parents") == 0
    assert _count(scratch, "children") == 0


def test_delete_inserted_counts_a_row_a_deferred_trigger_deleted_at_the_commit_as_gone(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """The row is there when the insert returns it and gone once the fill commits: the product
    removed it, which is no failure."""
    _run(
        connection,
        "create table items (id integer primary key, name text)",
        "create function discard() returns trigger language plpgsql as"
        " $$ begin delete from items where id = new.id; return null; end $$",
        "create constraint trigger discard after insert on items deferrable initially deferred"
        " for each row execute function discard()",
    )
    inserted = _generator().fill(connection, "0001", ["public.items"])
    assert _count(scratch, "items") == 0

    gone = delete_inserted(connection, inserted)

    assert gone == 1


COUNTING_KIDS = [
    "create table parents (id integer primary key, kids integer)",
    "create table kids (id integer primary key,"
    " parent_id integer not null references parents (id))",
    "create function count_kids() returns trigger language plpgsql as $$ begin"
    " if tg_op = 'INSERT' then"
    " update parents set kids = coalesce(kids, 0) + 1 where id = new.parent_id; return new;"
    " else update parents set kids = coalesce(kids, 0) - 1 where id = old.parent_id; return old;"
    " end if; end $$",
]


@pytest.mark.parametrize("events", ["insert or delete", "delete"])
def test_delete_inserted_finds_a_parent_the_deleting_of_its_child_rewrote(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]], events: str
) -> None:
    """Deleting the child updates the parent's counter, so the parent's row is another version of
    itself by the time the check deletes it: only its key still finds it. With the trigger on
    deletes alone the row has not moved before the cleanup starts."""
    _run(
        connection,
        *COUNTING_KIDS,
        f"create trigger count_kids after {events} on kids"
        " for each row execute function count_kids()",
    )
    inserted = _generator().fill(connection, "0001", ["public.parents", "public.kids"])

    gone = delete_inserted(connection, inserted)

    assert gone == 0
    assert _count(scratch, "parents") == 0
    assert _count(scratch, "kids") == 0


def test_delete_inserted_deletes_a_keyless_parent_row_only_from_the_parent_itself(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """A keyless parent's row is found at its address, but another table inheriting from it may
    hold a row at the very same address, which the delete must not reach."""
    _run(
        connection,
        "create table people (name text)",
        "create table staff (badge text) inherits (people)",
        "insert into staff (name, badge) values ('seed', 'b0')",
    )
    inserted = _generator().fill(connection, "0001", ["public.people"])
    _run(connection, "update only people set name = name || '!'")

    with pytest.raises(RowsMoved):
        delete_inserted(connection, inserted)

    assert _rows(scratch, "select name, badge from staff") == [("seed", "b0")]
    assert _rows(scratch, "select count(*) from only people") == [(1,)]


def test_delete_inserted_raises_rows_moved_for_a_keyless_row_that_was_rewritten(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    """Without a key the row is found at its physical address, which an update changes."""
    _run(connection, "create table notes (name text)")
    inserted = _generator().fill(connection, "0001", ["public.notes"])
    _run(connection, "update notes set name = name || '!'")

    with pytest.raises(RowsMoved):
        delete_inserted(connection, inserted)

    assert _count(scratch, "notes") == 1, "the row is not removed on a guess"


def test_delete_inserted_raises_rows_moved_for_a_keyless_row_that_is_gone(
    connection: psycopg.Connection[tuple[object, ...]],
) -> None:
    """A row the product deleted cannot be told from one it rewrote."""
    _run(connection, "create table notes (name text)")
    inserted = _generator().fill(connection, "0001", ["public.notes"])
    _run(connection, "delete from notes")

    with pytest.raises(RowsMoved):
        delete_inserted(connection, inserted)


def test_delete_inserted_finds_a_row_of_a_table_with_a_replica_identity_index_by_that_index(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table logs (code text not null, note text)",
        "create unique index logs_code on logs (code)",
        "alter table logs replica identity using index logs_code",
    )
    inserted = _generator().fill(connection, "0001", ["public.logs"])
    _run(connection, "update logs set note = note || '!'")

    gone = delete_inserted(connection, inserted)

    assert gone == 0
    assert _count(scratch, "logs") == 0


def test_delete_inserted_removes_the_row_of_a_keyed_partitioned_table_from_its_partition(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table events (id integer primary key, kind text) partition by hash (id)",
        "create table events_0 partition of events for values with (modulus 2, remainder 0)",
        "create table events_1 partition of events for values with (modulus 2, remainder 1)",
    )
    inserted = _generator().fill(connection, "0001", ["public.events"])
    _run(connection, "update events set kind = kind || '!'")

    gone = delete_inserted(connection, inserted)

    assert gone == 0
    assert _count(scratch, "events") == 0


# --- empty_tables ---------------------------------------------------------------------------------


def test_empty_tables_empties_the_tables_and_every_table_pointing_at_them(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table roots (id integer primary key)",
        "create table leaves (id integer primary key, root integer references roots (id))",
        "create table twigs (id integer primary key, leaf integer references leaves (id))",
        "create table apart (id integer primary key)",
        "insert into roots values (1)",
        "insert into leaves values (1, 1)",
        "insert into twigs values (1, 1)",
        "insert into apart values (1)",
    )

    emptied = empty_tables(connection, ["public.roots"])

    assert sorted(emptied) == ["public.leaves", "public.roots", "public.twigs"]
    assert _count(scratch, "roots") == 0
    assert _count(scratch, "leaves") == 0
    assert _count(scratch, "twigs") == 0
    assert _count(scratch, "apart") == 1


def test_empty_tables_empties_a_table_nothing_points_at_and_nothing_more(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table roots (id integer primary key)",
        "create table leaves (id integer primary key, root integer references roots (id))",
        "insert into roots values (1)",
        "insert into leaves values (1, 1)",
    )

    emptied = empty_tables(connection, ["public.leaves"])

    assert emptied == ["public.leaves"]
    assert _count(scratch, "roots") == 1


def test_empty_tables_empties_a_partitioned_table_and_a_cycle(
    scratch: DatabaseUrl, connection: psycopg.Connection[tuple[object, ...]]
) -> None:
    _run(
        connection,
        "create table events (id integer, kind integer) partition by hash (id)",
        "create table events_0 partition of events for values with (modulus 2, remainder 0)",
        "create table events_1 partition of events for values with (modulus 2, remainder 1)",
        "insert into events select g, g from generate_series(1, 10) g",
        "create table a (id integer primary key, b_id integer)",
        "create table b (id integer primary key, a_id integer references a (id))",
        "alter table a add foreign key (b_id) references b (id)",
        "insert into a values (1, null)",
        "insert into b values (1, 1)",
        "update a set b_id = 1",
    )

    emptied = empty_tables(connection, ["public.events", "public.a"])

    assert {"public.events", "public.a", "public.b"} <= set(emptied)
    assert _count(scratch, "events") == 0
    assert _count(scratch, "a") == 0
    assert _count(scratch, "b") == 0
