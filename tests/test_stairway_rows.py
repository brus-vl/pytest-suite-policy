"""The rows the stairway puts into the tables, and the hook a product uses where it cannot.

After each upgrade every table the revision created or changed, and every empty table, gets one row
(24). A table the generator cannot fill fails step ``rows`` with the table and the database's error
(25), unless the product's hook ``pytest_suite_migration_rows`` gives the rows (26); rows the hook
gives that the database refuses fail the same step (27). Since 0.8.1 a table that holds rows and
refuses the generated row on its own key or check is left as it is, and so is a table the hook
answers with an empty list (``test_stairway_left_tables``); a table that holds none still fails.

What was put in is read back by probe revisions (``alembic_projects.probe_rev``), which record what
their tables hold when they are upgraded, and by counts the downgrades take.
"""

from __future__ import annotations

import json
import re

import pytest
from alembic_projects import (
    CREATES_THE_FIRST_SCHEMA,
    CUSTOM_VERSION_ENV,
    SEARCH_PATH_ENV,
    Rev,
    assert_failed_at,
    column_rev,
    failures,
    hook_calls,
    hook_conftest,
    probe_rev,
    refusing_rows,
    run_stairway,
    sql,
    stairway_suite,
    table_rev,
)
from left_report import hook_line, left_lines, refused_line

pytestmark = pytest.mark.integration


def _created(revision: str, tables: dict[str, str], *, file: str = "") -> Rev:
    """One revision creating several tables (in the order given) and dropping them in the reverse
    order, refusing while any holds a row."""
    ordered = list(tables)
    any_rows = " or ".join(f"exists (select 1 from {name})" for name in ordered)
    return Rev(
        revision,
        upgrade="\n".join(sql(f"create table {name} ({tables[name]})") for name in ordered),
        downgrade=(
            f"refuse_if({'select ' + any_rows!r}, 'rows are still there')\n"
            + "\n".join(sql(f"drop table {name}") for name in reversed(ordered))
        ),
        file=file or f"{revision}_created.py",
    )


# --- 24: what is filled, and with what ------------------------------------------------------------

EVERY_TYPE = """
    ident integer generated always as identity primary key,
    serial_key serial,
    n integer unique,
    doubled integer generated always as (n * 2) stored,
    big bigint unique,
    small smallint unique,
    amount numeric(10, 2) unique,
    label text unique,
    short varchar(20) unique,
    flag boolean,
    born date unique,
    at_naive timestamp unique,
    at_zone timestamptz unique,
    at_time time unique,
    span interval unique,
    uid uuid unique,
    doc json,
    docb jsonb unique,
    blob bytea unique,
    addr inet unique,
    mood feeling,
    nums integer[] unique,
    tags text[] unique
"""
UNIQUE_COLUMNS = [
    "n",
    "big",
    "small",
    "amount",
    "label",
    "short",
    "born",
    "at_naive",
    "at_zone",
    "at_time",
    "span",
    "uid",
    "docb",
    "blob",
    "addr",
    "nums",
    "tags",
]
EVERYTHING = Rev(
    "0001",
    upgrade=(
        sql("create type feeling as enum ('calm', 'wild')")
        + "\n"
        + sql(f"create table everything ({' '.join(EVERY_TYPE.split())})")
    ),
    downgrade=(
        refusing_rows("everything")
        + "\n"
        + sql("drop table everything")
        + "\n"
        + sql("drop type feeling")
    ),
    file="0001_everything.py",
)
INDEXED = Rev(
    "0002",
    ("0001",),
    upgrade=sql("create index everything_short_idx on everything (short)"),
    downgrade=sql("drop index everything_short_idx"),
    file="0002_indexed.py",
)


def test_a_table_of_every_kind_of_column_is_filled_without_a_hook_and_never_repeats_a_value(
    with_urls: pytest.Pytester,
) -> None:
    """The second row comes from the revision that changes the table (an index): both stay."""
    project = stairway_suite(
        with_urls, (EVERYTHING, INDEXED, probe_rev("0003", ("0002",), "everything"))
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    rows = project.rows("everything", "0003")[0]
    assert len(rows) == 2
    for row in rows:
        empty = [name for name, value in row.items() if value is None]
        assert empty == [], "nullable columns get values too, and the database fills the rest"
    for name in UNIQUE_COLUMNS:
        values = [json.dumps(row[name], sort_keys=True) for row in rows]
        assert len(set(values)) == len(values), f"{name} repeats across the walk"
    assert [row["doubled"] for row in rows] == [row["n"] * 2 for row in rows]


def test_a_unique_column_of_a_type_without_room_for_it_leaves_the_table_when_it_is_filled_again(
    with_urls: pytest.Pytester,
) -> None:
    """Booleans take the first value of their domain and are not unique: the row the fill of 0001's
    refill left holds ``false``, so at 0002 the table holds rows and the generated one is refused
    on its own key. It is left as it was and named; before 0.8.1 this failed step ``rows``."""
    flags = table_rev("0001", (), "flags", "id integer primary key, flag boolean unique")
    color = column_rev("0002", ("0001",), "flags", "color", "text")
    stairway_suite(with_urls, (flags, color))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert left_lines(result) == [refused_line("public.flags", ["0002"], "flags_flag_key")]


ORDER_OF_KEYS = _created(
    "0001",
    {
        "z_parent": "id integer primary key",
        "m_middle": "id integer primary key, parent_id integer not null references z_parent (id)",
        "a_child": "id integer primary key, middle_id integer not null references m_middle (id)",
    },
    file="0001_keys.py",
)


def test_tables_are_filled_in_the_order_foreign_keys_point(with_urls: pytest.Pytester) -> None:
    """The names run against the keys: a child sorts before its parent."""
    project = stairway_suite(
        with_urls,
        (
            ORDER_OF_KEYS,
            probe_rev("0002", ("0001",), "z_parent", "m_middle", "a_child"),
        ),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    parents = project.rows("z_parent", "0002")[0]
    middles = project.rows("m_middle", "0002")[0]
    children = project.rows("a_child", "0002")[0]
    assert len(parents) == len(middles) == len(children) == 1
    assert middles[0]["parent_id"] == parents[0]["id"]
    assert children[0]["middle_id"] == middles[0]["id"]


PARTITIONED = Rev(
    "0001",
    upgrade=(
        sql(
            "create table events (id integer not null, label text, primary key (id)) "
            "partition by hash (id)"
        )
        + "\n"
        + sql(
            "create table events_even partition of events for values with (modulus 2, remainder 0)"
        )
        + "\n"
        + sql(
            "create table events_odd partition of events for values with (modulus 2, remainder 1)"
        )
    ),
    downgrade=refusing_rows("events") + "\n" + sql("drop table events"),
    file="0001_events.py",
)


def test_a_partitioned_table_is_filled_through_its_parent_and_never_a_partition_directly(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(
        with_urls,
        (
            PARTITIONED,
            probe_rev("0002", ("0001",), "events", "events_even", "events_odd"),
        ),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.rows("events", "0002")[0]) == 1, "one row through the parent"
    held = len(project.rows("events_even", "0002")[0]) + len(project.rows("events_odd", "0002")[0])
    assert held == 1, "the same row, in the partition it belongs to"


USERS = table_rev("0001", (), "users", "id integer primary key, name text")
PROFILES = table_rev(
    "0002",
    ("0001",),
    "profiles",
    "user_id integer not null unique references users (id), bio text",
)
NOTED = Rev(
    "0003",
    ("0002",),
    upgrade=sql("alter table profiles add column note text"),
    downgrade=(
        "saw('attempt', 'users', 'profiles')\n"
        "refuse_if('select exists (select 1 from profiles where note is not null)', 'note')\n"
        + sql("alter table profiles drop column note")
    ),
    file="0003_noted.py",
)


def test_a_one_to_one_table_refilled_with_no_free_parent_adds_one_and_loses_it_with_the_fill(
    with_urls: pytest.Pytester,
) -> None:
    """The only user has a profile, so the refill adds a user; the refusal then removes both."""
    project = stairway_suite(with_urls, (USERS, PROFILES, NOTED))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert project.counts("attempt", "0003") == [
        {"users": 2, "profiles": 2},
        {"users": 1, "profiles": 1},
    ]


# --- 24: the version table ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("table", "env"),
    [
        ("public.alembic_version", None),
        ("meta.schema_history", CUSTOM_VERSION_ENV),
    ],
    ids=["the default", "a name and a schema of the product's own"],
)
def test_the_version_table_gets_no_row_wherever_env_puts_it(
    with_urls: pytest.Pytester, table: str, env: str | None
) -> None:
    chain = (
        table_rev("0001", (), "widgets", "id integer primary key", file="0001_widgets.py"),
        column_rev("0002", ("0001",), "widgets", "color", "text", file="0002_color.py"),
        probe_rev("0003", ("0002",), table),
    )
    project = stairway_suite(with_urls, chain, env=env)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    found = project.rows(table, "0003")
    assert len(found) == 2, "the probe was upgraded, undone and upgraded again"
    assert found == [[{"version_num": "0002"}]] * 2, "only what Alembic wrote"


def test_a_revision_that_creates_the_first_schema_of_the_search_path_leaves_the_version_table(
    with_urls: pytest.Pytester,
) -> None:
    """``env.py`` puts ``app`` first in the search path and no schema on the version table: the
    revision creates ``app`` and the connection's current schema becomes it, but Alembic's table
    stays in ``public`` and the walk must go on reading it there."""
    chain = (CREATES_THE_FIRST_SCHEMA, probe_rev("0002", ("0001",), "public.alembic_version"))
    project = stairway_suite(with_urls, chain, env=SEARCH_PATH_ENV)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    found = project.rows("public.alembic_version", "0002")
    assert found == [[{"version_num": "0001"}]] * 2, "upgraded, undone and upgraded again"


# --- 24: a cycle of keys --------------------------------------------------------------------------

CYCLE = Rev(
    "0001",
    upgrade=(
        sql("create table cyc_a (id integer primary key, b_id integer not null)")
        + "\n"
        + sql(
            "create table cyc_b (id integer primary key, a_id integer not null "
            "references cyc_a (id) deferrable initially immediate)"
        )
        + "\n"
        + sql(
            "alter table cyc_a add constraint cyc_a_b_fk foreign key (b_id) "
            "references cyc_b (id) deferrable initially immediate"
        )
    ),
    downgrade=(
        "refuse_if('select exists (select 1 from cyc_a) or exists (select 1 from cyc_b)', 'rows')\n"
        + sql("drop table cyc_a, cyc_b")
    ),
    file="0001_cycle.py",
)
CLOSE_THE_CYCLE = hook_conftest(
    """
    if table not in ("public.cyc_a", "public.cyc_b"):
        return None
    other = "public.cyc_b" if table == "public.cyc_a" else "public.cyc_a"
    if table in PENDING:
        key = PENDING.pop(table)
    else:
        key = serial
        PENDING[other] = key
    if table == "public.cyc_a":
        return [{"id": key, "b_id": key}]
    return [{"id": key, "a_id": key}]
    """,
    prelude="PENDING = {}",
)


def test_a_cycle_of_non_null_keys_is_filled_when_they_are_deferrable_and_the_hook_closes_it(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(
        with_urls,
        (CYCLE, probe_rev("0002", ("0001",), "cyc_a", "cyc_b")),
        conftest=CLOSE_THE_CYCLE,
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.rows("cyc_a", "0002")[0]) == 1
    assert len(project.rows("cyc_b", "0002")[0]) == 1
    tables = {call["table"] for call in hook_calls(with_urls.path)}
    assert {"public.cyc_a", "public.cyc_b"} <= tables


def test_a_cycle_of_non_null_keys_with_no_hook_fails_naming_the_tables_of_the_cycle(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, (CYCLE,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_cycle.py")
    assert "public.cyc_a" in text
    assert "public.cyc_b" in text


@pytest.mark.parametrize("deferrable", ["", " deferrable initially immediate"])
def test_a_non_null_self_reference_with_no_hook_fails_naming_the_table(
    with_urls: pytest.Pytester, deferrable: str
) -> None:
    nodes = table_rev(
        "0001",
        (),
        "nodes",
        f"id integer primary key, parent_id integer not null references nodes (id){deferrable}",
        file="0001_nodes.py",
    )
    stairway_suite(with_urls, (nodes,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_nodes.py")
    assert "public.nodes" in text


def test_a_deferrable_self_reference_is_filled_when_the_hook_gives_a_row_that_points_at_itself(
    with_urls: pytest.Pytester,
) -> None:
    nodes = table_rev(
        "0001",
        (),
        "nodes",
        "id integer primary key, parent_id integer not null references nodes (id) "
        "deferrable initially immediate",
        file="0001_nodes.py",
    )
    hook = hook_conftest(
        """
        if table == "public.nodes":
            return [{"id": serial, "parent_id": serial}]
        return None
        """
    )
    project = stairway_suite(
        with_urls, (nodes, probe_rev("0002", ("0001",), "nodes")), conftest=hook
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    (row,) = project.rows("nodes", "0002")[0]
    assert row["id"] == row["parent_id"]


# --- 25: a table the generator cannot fill --------------------------------------------------------

CODES = table_rev(
    "0001",
    (),
    "codes",
    "id integer primary key, code text not null unique check (code ~ '^C-[0-9]+$')",
    file="0001_codes.py",
)


def test_a_table_the_generator_cannot_fill_fails_with_the_revision_the_table_and_the_error(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, (CODES,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_codes.py")
    assert "public.codes" in text
    assert "violates check constraint" in text, "the database's error"


# --- 26: the hook ---------------------------------------------------------------------------------

BOTH_TABLES = _created(
    "0001",
    {
        "codes": "id integer primary key, code text not null unique check (code ~ '^C-[0-9]+$')",
        "gadgets": "id integer primary key, label text",
    },
    file="0001_both.py",
)
# A change that drops no data and whose downgrade refuses nothing: the rows its fill puts in stay.
INDEX_ON_CODES = Rev(
    "0002",
    ("0001",),
    upgrade=sql("create index codes_code_idx on codes (code)"),
    downgrade=sql("drop index codes_code_idx"),
    file="0002_index.py",
)
CODES_FROM_THE_HOOK = hook_conftest(
    """
    if table == "public.codes":
        return [{"code": "C-%d" % serial}]
    return None
    """
)


def test_the_hook_is_asked_for_every_table_and_what_it_gives_fills_the_table_each_time(
    with_urls: pytest.Pytester,
) -> None:
    """The table of 25 passes with the hook, also when a later revision changes it and the table is
    filled again; ``serial`` makes each answer new."""
    project = stairway_suite(
        with_urls,
        (BOTH_TABLES, INDEX_ON_CODES, probe_rev("0003", ("0002",), "codes")),
        conftest=CODES_FROM_THE_HOOK,
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    calls = hook_calls(with_urls.path)
    first = {call["table"] for call in calls if call["revision"] == "0001"}
    assert first == {"public.codes", "public.gadgets"}, "every table, before the generator"
    again = [call["table"] for call in calls if call["revision"] == "0002"]
    assert again == ["public.codes"], "asked once for the table the revision changed"
    serials = [call["serial"] for call in calls]
    assert len(serials) == len(set(serials)), "the walk never gives a serial twice"
    codes = project.rows("codes", "0003")[0]
    assert len(codes) == 2
    assert all(row["code"].startswith("C-") for row in codes)


def test_rows_from_the_hook_override_only_the_columns_they_name_and_may_be_several(
    with_urls: pytest.Pytester,
) -> None:
    people = table_rev(
        "0001",
        (),
        "people",
        "id integer primary key, name text, age integer, born date, nickname text",
    )
    hook = hook_conftest(
        """
        if table == "public.people":
            return [
                {"name": "from the hook", "age": "42", "born": "2020-02-03"},
                {"name": "from the hook too"},
            ]
        return None
        """
    )
    project = stairway_suite(
        with_urls, (people, probe_rev("0002", ("0001",), "people")), conftest=hook
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    rows = {row["name"]: row for row in project.rows("people", "0002")[0]}
    assert set(rows) == {"from the hook", "from the hook too"}
    named = rows["from the hook"]
    assert (named["age"], named["born"]) == (42, "2020-02-03"), "cast to the column's type"
    for row in rows.values():
        assert row["id"] is not None
        assert row["nickname"] is not None, "a column the rows leave out is generated"
    assert rows["from the hook too"]["age"] is not None


def test_a_none_answer_lets_the_generator_fill_the_table(
    with_urls: pytest.Pytester,
) -> None:
    widgets = table_rev("0001", (), "widgets", "id integer primary key, name text not null")
    hook = hook_conftest("return None")
    project = stairway_suite(
        with_urls, (widgets, probe_rev("0002", ("0001",), "widgets")), conftest=hook
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert {call["table"] for call in hook_calls(with_urls.path)} == {"public.widgets"}
    (row,) = project.rows("widgets", "0002")[0]
    assert row["name"] is not None


# --- 27: a hook that fails the step ---------------------------------------------------------------

WIDGETS = table_rev("0001", (), "widgets", "id integer primary key, name text not null")


def test_an_empty_list_from_the_hook_leaves_the_table_as_it_was_and_the_report_names_it(
    with_urls: pytest.Pytester,
) -> None:
    """An empty list is the product's way to say "put no row here"; before 0.8.1 it failed step
    ``rows``."""
    project = stairway_suite(
        with_urls,
        (WIDGETS, probe_rev("0002", ("0001",), "widgets")),
        conftest=hook_conftest('return [] if table == "public.widgets" else None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert left_lines(result) == [hook_line("public.widgets", ["0001", "0002"])]
    assert project.rows("widgets", "0002") == [[], []], "no row was put in"


@pytest.mark.parametrize(
    "answer",
    [
        'raise ValueError("the hook is broken")',
        'return ["not a mapping"]',
        'return [{"no_such_column": 1}]',
    ],
    ids=["an exception", "rows that are not mappings", "a column the table does not have"],
)
def test_a_hook_that_raises_or_gives_what_is_not_rows_fails_the_rows_step_naming_the_table(
    with_urls: pytest.Pytester, answer: str
) -> None:
    stairway_suite(
        with_urls,
        (WIDGETS,),
        conftest=hook_conftest(f'if table == "public.widgets":\n    {answer}\nreturn None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_widgets.py")
    assert "public.widgets" in text


def test_a_hook_that_answers_with_a_number_fails_the_rows_step_naming_the_table(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(
        with_urls,
        (WIDGETS,),
        conftest=hook_conftest('return 5 if table == "public.widgets" else None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_widgets.py")
    assert "public.widgets" in text


ROUTED = Rev(
    "0001",
    upgrade="\n".join(
        [
            sql("create table logs (id integer, msg text)"),
            sql("create table logs_2026 () inherits (logs)"),
            sql(
                "create function route() returns trigger language plpgsql as"
                " $$ begin insert into logs_2026 values (new.*); return null; end $$"
            ),
            sql("create trigger route before insert on logs for each row execute function route()"),
        ]
    ),
    downgrade="\n".join(
        [
            sql("drop trigger route on logs"),
            sql("drop function route()"),
            sql("drop table logs_2026"),
            sql("drop table logs"),
        ]
    ),
    file="0001_routed.py",
)


def test_an_insert_that_returns_no_row_fails_the_rows_step_naming_the_table(
    with_urls: pytest.Pytester,
) -> None:
    """A trigger routes the row to an inheriting table and returns NULL, so the check cannot find
    the row again to remove it: a failure of the table, not of the package."""
    stairway_suite(with_urls, (ROUTED,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_routed.py")
    assert re.search(r"\bpublic\.logs\b", text), text


def test_rows_the_database_refuses_fail_the_rows_step_naming_the_table(
    with_urls: pytest.Pytester,
) -> None:
    """The hook gives the same key again when the table is filled again, after the next revision."""
    color = column_rev("0002", ("0001",), "widgets", "color", "text", file="0002_color.py")
    stairway_suite(
        with_urls,
        (WIDGETS, color),
        conftest=hook_conftest('return [{"id": 7}] if table == "public.widgets" else None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0002", "0002_color.py")
    assert "public.widgets" in text
    assert "duplicate key" in text, "the database's error"


DEFERRED = _created(
    "0001",
    {
        "p": "id integer primary key",
        "c": "id integer primary key, p_id integer not null references p (id) "
        "deferrable initially immediate",
        "z": "id integer primary key, c_id integer references c (id)",
    },
    file="0001_deferred.py",
)


def test_a_row_refused_only_at_the_commit_names_the_table_the_error_names(
    with_urls: pytest.Pytester,
) -> None:
    """``z`` is filled last, after ``c``; ``c``'s deferred key is checked when the fill ends."""
    stairway_suite(
        with_urls,
        (DEFERRED,),
        conftest=hook_conftest('return [{"p_id": 987654321}] if table == "public.c" else None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_deferred.py")
    assert "public.c" in text
    assert "public.z" not in text, "not the last table the fill was writing"
