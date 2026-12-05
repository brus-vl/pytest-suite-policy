"""The stairway's judgement of a downgrade: the schema it leaves, the data it drops, the refusals.

A downgrade is undone and compared on three counts. The schema after it has to be the schema before
the revision (criterion 17). It must not drop a table or column that holds data the check put in
(19), unless the revision declares it (20). And one that raises is a refusal only when it changed
nothing and passes once the rows are gone (21-23).
"""

from __future__ import annotations

import py_compile
import re

import pytest
from alembic_projects import (
    Rev,
    about,
    assert_failed_at,
    column_rev,
    data_rev,
    deviation_lines,
    failures,
    hook_conftest,
    probe_rev,
    refusals_counted,
    report_lines,
    run_stairway,
    sql,
    stairway_suite,
    summary_lines_of,
    table_rev,
)
from postgres_server import databases

pytestmark = pytest.mark.integration

WIDGETS = table_rev(
    "0001", (), "widgets", "id integer primary key, name text not null", file="0001_widgets.py"
)
PLAIN_WIDGETS = Rev(
    "0001",
    upgrade=sql("create table widgets (id integer primary key, name text)"),
    downgrade=sql("drop table widgets"),
    file="0001_widgets.py",
)


# --- 17: a downgrade that leaves the schema different ---------------------------------------------


def test_an_empty_downgrade_of_a_revision_that_created_a_table_fails_with_the_differing_lines(
    with_urls: pytest.Pytester,
) -> None:
    makes = Rev(
        "makes_gadgets",
        upgrade=sql("create table gadgets (id integer primary key)"),
        downgrade="pass",
        file="0001_gadgets.py",
    )
    stairway_suite(with_urls, (makes,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "makes_gadgets", "0001_gadgets.py")
    assert "gadgets" in text, "the differing lines name what was left"


def test_a_downgrade_that_leaves_an_enum_type_behind_fails_naming_it(
    with_urls: pytest.Pytester,
) -> None:
    makes = Rev(
        "makes_mood",
        upgrade=sql("create type mood as enum ('happy', 'sad')"),
        downgrade="pass",
        file="0001_mood.py",
    )
    stairway_suite(with_urls, (makes,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "makes_mood", "0001_mood.py")
    assert "mood" in text


def test_an_empty_downgrade_of_a_revision_that_changes_no_schema_is_legal(
    with_urls: pytest.Pytester,
) -> None:
    """Requirement 16: it has nothing to undo, so an empty body is not a defect."""
    seeds = data_rev(
        "0002",
        ("0001",),
        "insert into widgets (id, name) values (900001, 'seed') on conflict do nothing",
    )
    stairway_suite(with_urls, (WIDGETS, seeds))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)


def test_a_downgrade_that_leaves_the_schema_different_and_drops_data_reports_both(
    with_urls: pytest.Pytester,
) -> None:
    both = Rev(
        "both_ways",
        upgrade=(
            sql("create type mood as enum ('happy', 'sad')")
            + "\n"
            + sql("create table widgets (id integer primary key)")
        ),
        downgrade=sql("drop table widgets"),
        file="0001_both.py",
    )
    stairway_suite(with_urls, (both,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "both_ways", "0001_both.py")
    assert "mood" in text, "the type left behind"
    assert "public.widgets" in text, "the table dropped with the check's row in it"


# --- 19: a downgrade that drops what the check put in ---------------------------------------------


def test_a_downgrade_that_drops_a_table_holding_the_checks_row_fails_naming_it_and_its_rows(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, (PLAIN_WIDGETS,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_widgets.py")
    assert re.search(r"public\.widgets\s*\(1 rows\)", text), text


def test_a_table_the_revision_created_counts_only_what_was_added_after_its_upgrade(
    with_urls: pytest.Pytester,
) -> None:
    """The two seeds are the revision's own to remove; the check's row is not."""
    seeded = Rev(
        "seeded_kinds",
        upgrade=(
            sql("create table kinds (id serial primary key, label text not null unique)")
            + "\n"
            + sql("insert into kinds (label) values ('alpha'), ('beta')")
        ),
        downgrade=sql("drop table kinds"),
        file="0001_kinds.py",
    )
    stairway_suite(with_urls, (seeded,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert re.search(r"public\.kinds\s*\(1 rows\)", text), text
    assert "(3 rows)" not in text


def test_a_column_the_revision_added_and_a_downgrade_drops_fails_naming_it_and_its_values(
    with_urls: pytest.Pytester,
) -> None:
    """The generator gives nullable columns values too, so a dropped column is seen to hold some."""
    drops = Rev(
        "adds_color",
        ("0001",),
        upgrade=sql("alter table widgets add column color text"),
        downgrade=sql("alter table widgets drop column color"),
        file="0002_color.py",
    )
    stairway_suite(with_urls, (WIDGETS, drops))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "adds_color", "0002_color.py")
    assert re.search(r"public\.widgets\.color\s*\(1 values\)", text), text


LABELLED = table_rev(
    "0001", (), "widgets", "id integer primary key, label text", file="0001_widgets.py"
)


def test_a_type_change_undone_by_dropping_and_adding_the_column_counts_every_value_it_held(
    with_urls: pytest.Pytester,
) -> None:
    """The schema after the downgrade is the schema before, but the column is another column."""
    retype = Rev(
        "retype",
        ("0001",),
        upgrade=sql("alter table widgets alter column label type varchar(50)"),
        downgrade=(
            sql("alter table widgets drop column label")
            + "\n"
            + sql("alter table widgets add column label text")
        ),
        file="0002_retype.py",
    )
    stairway_suite(with_urls, (LABELLED, retype))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "retype", "0002_retype.py")
    assert re.search(r"public\.widgets\.label\s*\(2 values\)", text), text


def test_a_table_dropped_and_created_again_with_the_same_definition_counts_as_dropped(
    with_urls: pytest.Pytester,
) -> None:
    rebuild = Rev(
        "rebuild",
        ("0001",),
        upgrade=sql("alter table widgets add column extra text"),
        downgrade=(
            sql("drop table widgets")
            + "\n"
            + sql("create table widgets (id integer primary key, label text)")
        ),
        file="0002_rebuild.py",
    )
    stairway_suite(with_urls, (LABELLED, rebuild))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "rebuild", "0002_rebuild.py")
    assert re.search(r"public\.widgets\s*\(2 rows\)", text), text


def test_rows_a_revision_moved_into_a_table_it_created_do_not_hide_the_checks_own_row(
    with_urls: pytest.Pytester,
) -> None:
    """``archive`` starts with the row copied from ``events``; the check adds one; both are in it
    when the downgrade drops it, and only the check's counts."""
    events = table_rev(
        "0001", (), "events", "id integer primary key, payload text", file="0001_events.py"
    )
    archives = Rev(
        "archives",
        ("0001",),
        upgrade=(
            sql("create table archive (id integer primary key, payload text)")
            + "\n"
            + sql("insert into archive select id, payload from events")
        ),
        downgrade=sql("drop table archive"),
        file="0002_archives.py",
    )
    stairway_suite(with_urls, (events, archives))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "archives", "0002_archives.py")
    assert re.search(r"public\.archive\s*\(1 rows\)", text), text
    assert "public.archive (2 rows)" not in text


def test_a_nullable_self_reference_is_left_null_so_dropping_it_loses_no_data(
    with_urls: pytest.Pytester,
) -> None:
    nodes = table_rev(
        "0001", (), "nodes", "id integer primary key, label text", file="0001_nodes.py"
    )
    parent = Rev(
        "adds_parent",
        ("0001",),
        upgrade=sql("alter table nodes add column parent_id integer references nodes (id)"),
        downgrade=sql("alter table nodes drop column parent_id"),
        file="0002_parent.py",
    )
    project = stairway_suite(
        with_urls, (nodes, parent, probe_rev("0003", ("adds_parent",), "nodes"))
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    rows = project.rows("nodes", "0003")[0]
    assert len(rows) >= 2, "the first revision's row and the one the change added"
    assert [row["parent_id"] for row in rows] == [None] * len(rows)
    assert all(row["label"] is not None for row in rows), "other nullable columns do get values"


# --- 19: a partition is a table, and what the database fills is not the check's ----------------

ALWAYS_A = hook_conftest('return [{"kind": "a"}]')
A_AND_B = hook_conftest(
    'return [{"kind": "a"}, {"kind": "b"}] if table == "public.events" else None'
)
KEPT = 'DESTRUCTIVE_DOWNGRADE = "the events table is not kept by this test"'
PARTITIONED_EVENTS = sql("create table events (id integer, kind text) partition by list (kind)")
PARTITION_A = sql("create table events_a partition of events for values in ('a')")
PARTITION_B = sql("create table events_b partition of events for values in ('b')")
PLAIN_EVENTS_A = Rev(
    "0001",
    upgrade=sql("create table events_a (id integer, kind text)"),
    downgrade=sql("drop table events_a"),
    header=KEPT,
    file="0001_events_a.py",
)


def _attaches(downgrade: str) -> Rev:
    """A revision that partitions the table ``events_a`` was: a new parent takes it in."""
    return Rev(
        "partitions",
        ("0001",),
        upgrade=(
            PARTITIONED_EVENTS
            + "\n"
            + sql("alter table events attach partition events_a for values in ('a')")
        ),
        downgrade=downgrade,
        file="0002_partitions.py",
    )


def test_a_downgrade_that_drops_one_partition_holding_the_checks_row_names_that_partition(
    with_urls: pytest.Pytester,
) -> None:
    """The index makes ``events`` a changed table, so the check fills it again, into the new
    partition."""
    events = Rev(
        "0001",
        upgrade=PARTITIONED_EVENTS + "\n" + PARTITION_A,
        downgrade=sql("drop table events"),
        header=KEPT,
        file="0001_events.py",
    )
    grows = Rev(
        "adds_partition",
        ("0001",),
        upgrade=PARTITION_B + "\n" + sql("create index events_kind_idx on events (kind)"),
        downgrade=(sql("drop index events_kind_idx") + "\n" + sql("drop table events_b")),
        file="0002_partition.py",
    )
    answer = 'return [{"kind": "b" if revision == "adds_partition" else "a"}]'
    stairway_suite(with_urls, (events, grows), conftest=hook_conftest(answer))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "adds_partition", "0002_partition.py")
    assert re.search(r"public\.events_b\s*\(1 rows\)", text), text
    assert not re.search(r"public\.events_a\s*\(", text), "the partition that stays"
    assert not re.search(r"public\.events\s*\(", text), "the parent holds none of its own rows"


def test_a_partition_detached_and_kept_with_the_parent_dropped_loses_nothing(
    with_urls: pytest.Pytester,
) -> None:
    """The usual undo of partitioning a table that was there: its rows are still in it."""
    partitions = _attaches(
        sql("alter table events detach partition events_a") + "\n" + sql("drop table events")
    )
    stairway_suite(with_urls, (PLAIN_EVENTS_A, partitions), conftest=ALWAYS_A)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)


def test_a_partitioned_table_dropped_with_its_partitions_names_each_partition_and_its_rows(
    with_urls: pytest.Pytester,
) -> None:
    events = Rev(
        "0001",
        upgrade=PARTITIONED_EVENTS + "\n" + PARTITION_A + "\n" + PARTITION_B,
        downgrade=sql("drop table events"),
        file="0001_events.py",
    )
    stairway_suite(with_urls, (events,), conftest=A_AND_B)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_events.py")
    assert re.search(r"public\.events_a\s*\(1 rows\)", text), text
    assert re.search(r"public\.events_b\s*\(1 rows\)", text), text
    assert not re.search(r"public\.events\s*\(", text), "the parent holds none of its own rows"


def test_a_table_attached_as_a_partition_and_dropped_with_the_new_parent_is_named_with_all_it_held(
    with_urls: pytest.Pytester,
) -> None:
    """``events_a`` held the row of the first revision's fill and gets the second revision's, which
    goes through the new parent; the downgrade drops it with the parent and creates it again."""
    partitions = _attaches(
        sql("drop table events") + "\n" + sql("create table events_a (id integer, kind text)")
    )
    stairway_suite(with_urls, (PLAIN_EVENTS_A, partitions), conftest=ALWAYS_A)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "partitions", "0002_partitions.py")
    assert re.search(r"public\.events_a\s*\(2 rows\)", text), text
    assert not re.search(r"public\.events\s*\(", text), "the new parent held none"


RENAMES_THE_TABLE = Rev(
    "renames",
    ("0001",),
    upgrade=sql("alter table widgets rename to gadgets"),
    downgrade=(
        sql("drop table gadgets")
        + "\n"
        + sql("create table widgets (id integer primary key, name text not null)")
    ),
    file="0002_renames.py",
)


def test_a_table_the_revision_renamed_and_its_downgrade_drops_is_named_with_every_row_it_held(
    with_urls: pytest.Pytester,
) -> None:
    """``widgets`` held the first revision's row; renamed, it is filled again: two rows, all of
    them its own to lose, though the downgrade makes the old table again so the schema matches."""
    stairway_suite(with_urls, (WIDGETS, RENAMES_THE_TABLE))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "renames", "0002_renames.py")
    assert re.search(r"public\.gadgets\s*\(2 rows\)", text), text


def test_a_column_the_revision_renamed_and_its_downgrade_drops_counts_every_value_it_held(
    with_urls: pytest.Pytester,
) -> None:
    renames = Rev(
        "renames",
        ("0001",),
        upgrade=sql("alter table widgets rename column label to title"),
        downgrade=(
            sql("alter table widgets drop column title")
            + "\n"
            + sql("alter table widgets add column label text")
        ),
        file="0002_renames.py",
    )
    stairway_suite(with_urls, (LABELLED, renames))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "renames", "0002_renames.py")
    assert re.search(r"public\.widgets\.title\s*\(2 values\)", text), text


def test_a_table_the_revision_created_and_renamed_counts_only_what_was_added_after_its_upgrade(
    with_urls: pytest.Pytester,
) -> None:
    kinds = Rev(
        "kinds",
        upgrade=(
            sql("create table kinds (id serial primary key, label text not null unique)")
            + "\n"
            + sql("insert into kinds (label) values ('alpha'), ('beta')")
            + "\n"
            + sql("alter table kinds rename to kinds_x")
        ),
        downgrade=sql("drop table kinds_x"),
        file="0001_kinds.py",
    )
    stairway_suite(with_urls, (kinds,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert re.search(r"public\.kinds_x\s*\(1 rows\)", text), text
    assert "(3 rows)" not in text


KINDS_A_AND_B = hook_conftest(
    'if table == "public.events_b":\n'
    '    return [{"kind": "b"}]\n'
    'return [{"kind": "a"}, {"kind": "b"}, {"kind": "b"}]'
)
TWO_PARTITIONS = Rev(
    "0001",
    upgrade=PARTITIONED_EVENTS + "\n" + PARTITION_A + "\n" + PARTITION_B,
    downgrade=sql("drop table events"),
    header=KEPT,
    file="0001_events.py",
)


def test_a_partition_the_revision_detaches_and_its_downgrade_attaches_back_loses_nothing(
    with_urls: pytest.Pytester,
) -> None:
    detaches = Rev(
        "detaches",
        ("0001",),
        upgrade=sql("alter table events detach partition events_b"),
        downgrade=sql("alter table events attach partition events_b for values in ('b')"),
        file="0002_detaches.py",
    )
    stairway_suite(with_urls, (TWO_PARTITIONS, detaches), conftest=KINDS_A_AND_B)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)


def test_a_column_dropped_from_a_partitioned_table_is_named_per_partition(
    with_urls: pytest.Pytester,
) -> None:
    adds = Rev(
        "adds_note",
        ("0001",),
        upgrade=sql("alter table events add column note text"),
        downgrade=sql("alter table events drop column note"),
        file="0002_note.py",
    )
    stairway_suite(with_urls, (TWO_PARTITIONS, adds), conftest=KINDS_A_AND_B)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "adds_note", "0002_note.py")
    assert re.search(r"public\.events_a\.note\s*\(1 values\)", text), text
    assert re.search(r"public\.events_b\.note\s*\(2 values\)", text), text
    assert not re.search(r"public\.events\.note", text), "the partitioned table holds none"


def test_a_column_dropped_from_a_parent_and_its_child_is_counted_once_per_table(
    with_urls: pytest.Pytester,
) -> None:
    family = Rev(
        "0001",
        upgrade=(
            sql("create table people (id integer, name text)")
            + "\n"
            + sql("create table staff (badge text) inherits (people)")
        ),
        downgrade=sql("drop table staff") + "\n" + sql("drop table people"),
        header=KEPT,
        file="0001_family.py",
    )
    adds = Rev(
        "adds_nick",
        ("0001",),
        upgrade=sql("alter table people add column nick text"),
        downgrade=sql("alter table people drop column nick"),
        file="0002_nick.py",
    )
    stairway_suite(with_urls, (family, adds))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "adds_nick", "0002_nick.py")
    assert re.search(r"public\.people\.nick\s*\(1 values\)", text), text
    assert re.search(r"public\.staff\.nick\s*\(1 values\)", text), text
    assert "(2 values)" not in text, "the child's values are not the parent's as well"


COPY_AND_SWAP = Rev(
    "rebuilds",
    ("0001",),
    upgrade=(
        sql("create table widgets_new (id integer primary key, name text not null)")
        + "\n"
        + sql("insert into widgets_new select id, name from widgets")
        + "\n"
        + sql("drop table widgets")
        + "\n"
        + sql("alter table widgets_new rename to widgets")
        + "\n"
        + sql("alter index widgets_new_pkey rename to widgets_pkey")
    ),
    downgrade=(
        sql("drop table widgets")
        + "\n"
        + sql("create table widgets (id integer primary key, name text not null)")
    ),
    file="0002_rebuilds.py",
)


def test_a_table_rebuilt_by_copy_and_swap_gets_the_checks_row_so_its_lossy_downgrade_fails(
    with_urls: pytest.Pytester,
) -> None:
    """The schema is the same, so only that the table is new says it must be filled; the copied
    row is the revision's own and the check's is what the downgrade loses."""
    stairway_suite(with_urls, (WIDGETS, COPY_AND_SWAP))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "rebuilds", "0002_rebuilds.py")
    assert re.search(r"public\.widgets\s*\(1 rows\)", text), text


# --- 21: a table the revision built anew is emptied on the second refusal, like a created one ----

KEPT_WIDGETS = Rev(
    "0001",
    upgrade=sql("create table widgets (id integer primary key, name text not null)"),
    downgrade=sql("drop table widgets"),
    header='DESTRUCTIVE_DOWNGRADE = "the widgets of this test are not kept"',
    file="0001_widgets.py",
)
REFUSES_WHILE_ROWS = "refuse_if('select exists (select 1 from widgets)', 'widgets holds rows')\n"
WIDGETS_AGAIN = sql("create table widgets (id integer primary key, name text not null)")


def _copy_and_swap(temporary: str) -> str:
    """Statements that build ``widgets`` anew under its own name, with every row and the schema
    unchanged, key name included."""
    return "\n".join(
        [
            sql(f"create table {temporary} (id integer primary key, name text not null)"),
            sql(f"insert into {temporary} select id, name from widgets"),
            sql("drop table widgets"),
            sql(f"alter table {temporary} rename to widgets"),
            sql(f"alter index {temporary}_pkey rename to widgets_pkey"),
        ]
    )


REBUILDS_REFUSING = Rev(
    "rebuilds",
    ("0001",),
    upgrade=_copy_and_swap("widgets_new"),
    downgrade=REFUSES_WHILE_ROWS + sql("drop table widgets") + "\n" + WIDGETS_AGAIN,
    file="0002_rebuilds.py",
)
INDEXES_REFUSING = Rev(
    "indexes",
    ("0001",),
    upgrade=sql("create index widgets_name_idx on widgets (name)"),
    downgrade=REFUSES_WHILE_ROWS + sql("drop index widgets_name_idx"),
    file="0002_indexes.py",
)


def test_a_table_rebuilt_by_copy_and_swap_is_emptied_on_the_second_refusal_and_the_walk_passes(
    with_urls: pytest.Pytester,
) -> None:
    """It refuses while the table holds rows: with the check's row removed the copied one is still
    there, so only emptying the table lets it through, as for a table created under a new name."""
    project = stairway_suite(
        with_urls, (KEPT_WIDGETS, REBUILDS_REFUSING, probe_rev("0003", ("rebuilds",), "widgets"))
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.downgrades("rebuilds")) == 3, "as it was, after the rows, after the tables"
    lines = report_lines(result)
    assert any(refusals_counted(line, 2) for line in lines), lines
    assert all(rows for rows in project.rows("widgets", "0003")), "filled again for the next one"


def test_a_failure_after_the_walk_emptied_a_rebuilt_table_names_it_and_the_revision(
    with_urls: pytest.Pytester,
) -> None:
    explodes = Rev("explodes", ("rebuilds",), upgrade=sql("select 1/0"), file="0003_explodes.py")
    stairway_suite(with_urls, (KEPT_WIDGETS, REBUILDS_REFUSING, explodes))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "upgrade", "explodes", "0003_explodes.py")
    assert "rebuilds" in text, "the revision at which the walk emptied a table"
    assert "public.widgets" in text, "and the table"


def test_the_same_refusal_of_a_revision_that_only_adds_an_index_is_emptied_the_same_way(
    with_urls: pytest.Pytester,
) -> None:
    """The control: a changed table, not a rebuilt one."""
    project = stairway_suite(with_urls, (KEPT_WIDGETS, INDEXES_REFUSING))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.downgrades("indexes")) == 3
    lines = report_lines(result)
    assert any(refusals_counted(line, 2) for line in lines), lines


# --- 19: a table rebuilt in the upgrade and rebuilt back in the downgrade ----------------------

REBUILDS_AND_BACK = Rev(
    "rebuilds_back",
    ("0001",),
    upgrade=_copy_and_swap("widgets_new"),
    downgrade=_copy_and_swap("widgets_old"),
    file="0002_rebuilds_back.py",
)
COPIED_BACK = "the rows are copied back and the table is another one"


def test_a_table_rebuilt_and_rebuilt_back_counts_as_dropped_with_the_checks_row(
    with_urls: pytest.Pytester,
) -> None:
    """Known consequence: every row is copied back, but the table is dropped and created again, so
    the check's row in it is reported lost."""
    stairway_suite(with_urls, (KEPT_WIDGETS, REBUILDS_AND_BACK))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "rebuilds_back", "0002_rebuilds_back.py")
    assert re.search(r"public\.widgets\s*\(1 rows\)", text), text


def test_a_revision_that_rebuilds_a_table_and_back_passes_when_it_declares_the_drop(
    with_urls: pytest.Pytester,
) -> None:
    declared = Rev(
        REBUILDS_AND_BACK.id,
        REBUILDS_AND_BACK.down,
        upgrade=REBUILDS_AND_BACK.upgrade,
        downgrade=REBUILDS_AND_BACK.downgrade,
        header=f'DESTRUCTIVE_DOWNGRADE = "{COPIED_BACK}"',
        file=REBUILDS_AND_BACK.file,
    )
    stairway_suite(with_urls, (KEPT_WIDGETS, declared))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    found = about(deviation_lines(result), "rebuilds_back", "public.widgets", COPIED_BACK)
    assert len(found) == 1, deviation_lines(result)


# --- 19: columns the database fills ---------------------------------------------------------------


def test_dropping_a_stored_generated_column_the_revision_added_is_no_loss(
    with_urls: pytest.Pytester,
) -> None:
    sums = table_rev("0001", (), "sums", "a integer primary key", file="0001_sums.py")
    computed = Rev(
        "adds_double",
        ("0001",),
        upgrade=sql("alter table sums add column b integer generated always as (a * 2) stored"),
        downgrade=sql("alter table sums drop column b"),
        file="0002_double.py",
    )
    stairway_suite(with_urls, (sums, computed))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)


@pytest.mark.parametrize(
    "definition",
    [
        "integer generated always as identity",
        "integer generated by default as identity",
        "serial",
    ],
    ids=["identity always", "identity by default", "serial"],
)
def test_dropping_a_column_the_database_numbers_still_fails_naming_its_values(
    with_urls: pytest.Pytester, definition: str
) -> None:
    numbered = Rev(
        "adds_number",
        ("0001",),
        upgrade=sql(f"alter table widgets add column seq {definition}"),
        downgrade=sql("alter table widgets drop column seq"),
        file="0002_number.py",
    )
    stairway_suite(with_urls, (WIDGETS, numbered))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "adds_number", "0002_number.py")
    assert re.search(r"public\.widgets\.seq\s*\(1 values\)", text), text


# --- 20: a deliberate drop ------------------------------------------------------------------------

REASON = "rebuilt from the import log"


def _destructive(header: str, revision: str = "0001") -> Rev:
    return Rev(
        revision,
        upgrade=PLAIN_WIDGETS.upgrade,
        downgrade=PLAIN_WIDGETS.downgrade,
        file="0001_widgets.py",
        header=header,
    )


@pytest.mark.parametrize(
    "header",
    [
        f'DESTRUCTIVE_DOWNGRADE = "{REASON}"',
        f'DESTRUCTIVE_DOWNGRADE: str = "{REASON}"',
    ],
    ids=["plain assignment", "annotated assignment"],
)
def test_a_declared_drop_passes_and_the_report_gives_the_revision_what_it_dropped_and_why(
    with_urls: pytest.Pytester, header: str
) -> None:
    stairway_suite(with_urls, (_destructive(header),))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK
    mine = about(deviation_lines(result), "0001", "public.widgets", REASON)
    assert len(mine) == 1, report_lines(result)


def test_a_revision_that_declares_a_drop_and_drops_nothing_is_reported_as_such(
    with_urls: pytest.Pytester,
) -> None:
    declared = table_rev(
        "0001",
        (),
        "widgets",
        "id integer primary key",
        file="0001_widgets.py",
        header=f'DESTRUCTIVE_DOWNGRADE = "{REASON}"',
    )
    stairway_suite(with_urls, (declared,))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    mine = about(deviation_lines(result), "0001", REASON)
    assert len(mine) == 1, report_lines(result)
    assert "public.widgets" not in mine[0], "it dropped nothing, and the line does not say it did"


@pytest.mark.parametrize(
    "header",
    [
        'DESTRUCTIVE_DOWNGRADE = ""',
        'def declare():\n    DESTRUCTIVE_DOWNGRADE = "rebuilt from the import log"',
        'class Declared:\n    DESTRUCTIVE_DOWNGRADE = "rebuilt from the import log"',
        'if True:\n    DESTRUCTIVE_DOWNGRADE = "rebuilt from the import log"',
        '"""DESTRUCTIVE_DOWNGRADE = "rebuilt from the import log" """',
    ],
    ids=["empty string", "inside a function", "inside a class", "inside a condition", "docstring"],
)
def test_what_is_not_a_declaration_does_not_excuse_the_drop(
    with_urls: pytest.Pytester, header: str
) -> None:
    stairway_suite(with_urls, (_destructive(header),))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_widgets.py")
    assert "public.widgets" in text
    assert not about(deviation_lines(result), "0001", REASON)


def test_two_declarations_in_one_revision_fail_setup_naming_the_file(
    with_urls: pytest.Pytester,
) -> None:
    before = databases()
    twice = _destructive(f'DESTRUCTIVE_DOWNGRADE = "{REASON}"\nDESTRUCTIVE_DOWNGRADE = "again"')
    project = stairway_suite(with_urls, (twice,))

    result = run_stairway(with_urls)

    result.assert_outcomes(errors=1)  # setup failed
    text = failures(result)
    assert_failed_at(text, "setup", file="0001_widgets.py")
    assert project.upgrades() == [], "nothing was upgraded"
    assert not [name for name in databases() - before if name.endswith("_mig1")]


def test_a_declaration_covers_the_whole_revision(with_urls: pytest.Pytester) -> None:
    """Two tables dropped in one revision: one declaration, one deviation naming both."""
    two = Rev(
        "0001",
        upgrade=(
            sql("create table widgets (id integer primary key)")
            + "\n"
            + sql("create table gadgets (id integer primary key)")
        ),
        downgrade=sql("drop table widgets") + "\n" + sql("drop table gadgets"),
        file="0001_two.py",
        header=f'DESTRUCTIVE_DOWNGRADE = "{REASON}"',
    )
    stairway_suite(with_urls, (two,))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    mine = about(deviation_lines(result), "0001", REASON)
    assert len(mine) == 1, report_lines(result)
    assert "public.widgets" in mine[0]
    assert "public.gadgets" in mine[0]


NON_UTF8 = [
    ("latin-1", "the caf\u00e9 ledger is archived elsewhere"),
    ("iso-8859-15", "the ledger of 5 \u20ac and more is archived elsewhere"),
]


def _declared_drop(reason: str) -> Rev:
    return Rev(
        "marked",
        upgrade=sql("create table widgets (id integer primary key, name text)"),
        downgrade=sql("drop table widgets"),
        header=f'DESTRUCTIVE_DOWNGRADE = "{reason}"',
        file="0001_marked.py",
    )


@pytest.mark.parametrize(("encoding", "reason"), NON_UTF8, ids=[name for name, _ in NON_UTF8])
def test_a_drop_declared_in_a_source_of_another_encoding_passes_and_is_reported_with_its_reason(
    with_urls: pytest.Pytester, encoding: str, reason: str
) -> None:
    project = stairway_suite(with_urls, (_declared_drop(reason),))
    path = project.root / "migrations" / "versions" / "0001_marked.py"
    path.write_bytes((f"# -*- coding: {encoding} -*-\n" + path.read_text()).encode(encoding))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    found = about(deviation_lines(result), "marked", reason)
    assert len(found) == 1, deviation_lines(result)


def test_a_drop_declared_by_a_revision_shipped_without_source_passes_and_is_reported(
    with_urls: pytest.Pytester,
) -> None:
    reason = "the audit trail before this revision is archived elsewhere"
    project = stairway_suite(with_urls, (_declared_drop(reason),), ini_extra="sourceless = true\n")
    source = project.root / "migrations" / "versions" / "0001_marked.py"
    py_compile.compile(str(source), cfile=str(source.with_suffix(".pyc")), doraise=True)
    source.unlink()

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(about(deviation_lines(result), "marked", reason)) == 1, deviation_lines(result)


# --- 21: a refusal --------------------------------------------------------------------------------

REFUSES_FIRST = Rev(
    "changes",
    ("0001",),
    upgrade=sql("alter table widgets add column color text"),
    downgrade=(
        "saw('attempt', 'widgets')\n"
        "refuse_if('select exists (select 1 from widgets where color is not null)', 'color')\n"
        + sql("alter table widgets drop column color")
    ),
    file="0002_changes.py",
)


def test_a_refusal_removes_the_rows_of_the_last_fill_and_tries_again(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, (WIDGETS, REFUSES_FIRST))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert project.counts("attempt", "changes") == [{"widgets": 2}, {"widgets": 1}], (
        "the first revision's row and the change's; then the first revision's alone"
    )


REFUSES_ALWAYS_WHILE_ROWS = Rev(
    "changes",
    ("0001",),
    upgrade=sql("alter table widgets add column color text"),
    downgrade=(
        "saw('attempt', 'widgets')\n"
        "refuse_if('select exists (select 1 from widgets)', 'widgets holds rows')\n"
        + sql("alter table widgets drop column color")
    ),
    file="0002_changes.py",
)


def test_when_it_refuses_again_the_revisions_tables_are_emptied_and_the_walk_goes_on(
    with_urls: pytest.Pytester,
) -> None:
    after = data_rev("0003", ("changes",), "select 1", observe=("widgets",))
    project = stairway_suite(with_urls, (WIDGETS, REFUSES_ALWAYS_WHILE_ROWS, after))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert project.counts("attempt", "changes") == [
        {"widgets": 2},
        {"widgets": 1},
        {"widgets": 0},
    ]
    assert all(counts["widgets"] >= 1 for counts in project.counts("before", "0003")), (
        "the emptied table is filled again, so the next upgrade runs with rows"
    )


def test_emptying_takes_the_tables_whose_keys_point_at_the_revisions_tables_too(
    with_urls: pytest.Pytester,
) -> None:
    shipments = table_rev(
        "0002",
        ("0001",),
        "shipments",
        "id integer primary key, widget_id integer not null references widgets (id)",
        file="0002_shipments.py",
    )
    changes = Rev(
        "changes",
        ("0002",),
        upgrade=sql("alter table widgets add column color text"),
        downgrade=(
            "saw('attempt', 'widgets', 'shipments')\n"
            "refuse_if('select exists (select 1 from widgets)', 'widgets holds rows')\n"
            + sql("alter table widgets drop column color")
        ),
        file="0003_changes.py",
    )
    project = stairway_suite(with_urls, (WIDGETS, shipments, changes))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    attempts = project.counts("attempt", "changes")
    assert [a["widgets"] for a in attempts] == [2, 1, 0]
    assert attempts[-1]["shipments"] == 0, "a child row would have kept the parent rows from going"


def test_the_report_counts_the_refusals(with_urls: pytest.Pytester) -> None:
    """Two revisions refuse once each (their rows are there); the third has nothing to refuse."""
    seeds = data_rev("0003", ("0002",), "select 1")
    stairway_suite(
        with_urls,
        (
            WIDGETS,
            column_rev("0002", ("0001",), "widgets", "color", "text", file="0002_color.py"),
            seeds,
        ),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert any(refusals_counted(line, 2) for line in report_lines(result)), report_lines(result)


def test_a_revision_that_refuses_twice_counts_two_refusals_not_one(
    with_urls: pytest.Pytester,
) -> None:
    """A refusal is one refused attempt: it refuses with the last fill's rows in, and again with
    only the earlier ones."""
    kept = Rev(
        "0001",
        upgrade=sql("create table widgets (id integer primary key, name text not null)"),
        downgrade=sql("drop table widgets"),
        header='DESTRUCTIVE_DOWNGRADE = "the widgets of this test are not kept"',
        file="0001_widgets.py",
    )
    refusing = Rev(
        "changes",
        ("0001",),
        upgrade=sql("alter table widgets add column color text"),
        downgrade=(
            "refuse_if('select exists (select 1 from widgets)', 'widgets holds rows')\n"
            + sql("alter table widgets drop column color")
        ),
        file="0002_changes.py",
    )
    stairway_suite(with_urls, (kept, refusing))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    lines = report_lines(result)
    assert any(refusals_counted(line, 2) for line in lines), lines
    assert not any(refusals_counted(line, 1) for line in lines), lines


# --- 21: the product's own triggers touch the rows the check put in ------------------------------

ROWS_ARE_THERE = "refuse_if({query!r}, 'rows are still there')\n"


def _guarded(*tables: str) -> str:
    """The start of a downgrade that refuses while any of ``tables`` holds a row."""
    query = "select " + " or ".join(f"exists (select 1 from {name})" for name in tables)
    return ROWS_ARE_THERE.format(query=query)


COUNTER_CACHE = Rev(
    "0001",
    upgrade="\n".join(
        [
            sql("create table authors (id integer primary key, posts integer)"),
            sql(
                "create table posts (id integer primary key,"
                " author_id integer not null references authors (id))"
            ),
            sql(
                "create function count_post() returns trigger language plpgsql as $$ begin"
                " update authors set posts = coalesce(posts, 0) + 1 where id = new.author_id;"
                " return null; end $$"
            ),
            sql(
                "create trigger count_post after insert on posts"
                " for each row execute function count_post()"
            ),
        ]
    ),
    downgrade=_guarded("posts", "authors")
    + "\n".join(
        [
            sql("drop trigger count_post on posts"),
            sql("drop function count_post()"),
            sql("drop table posts"),
            sql("drop table authors"),
        ]
    ),
    file="0001_counter_cache.py",
)


def test_a_counter_cache_trigger_that_rewrites_the_checks_row_does_not_fail_the_cleanup(
    with_urls: pytest.Pytester,
) -> None:
    """Inserting the child updates the parent's row, which moves it; its key still finds it, so the
    refused downgrade is retried on the tables without the check's rows and passes."""
    project = stairway_suite(with_urls, (COUNTER_CACHE,))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.downgrades("0001")) == 2, "refused once, passed once"
    lines = report_lines(result)
    assert any(refusals_counted(line, 1) for line in lines), lines


DETACHING = Rev(
    "0001",
    upgrade="\n".join(
        [
            sql("create table parents (id integer primary key)"),
            sql(
                "create table children (id integer primary key,"
                " parent_id integer references parents (id))"
            ),
            sql(
                "create function detach() returns trigger language plpgsql as $$ begin"
                " update children set parent_id = null where parent_id = old.id; return old; end $$"
            ),
            sql(
                "create trigger detach before delete on parents"
                " for each row execute function detach()"
            ),
        ]
    ),
    downgrade=_guarded("children", "parents")
    + "\n".join(
        [
            sql("drop trigger detach on parents"),
            sql("drop function detach()"),
            sql("drop table children"),
            sql("drop table parents"),
        ]
    ),
    file="0001_detaching.py",
)


def test_a_delete_trigger_that_rewrites_another_row_the_fill_put_in_does_not_fail_the_cleanup(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, (DETACHING,))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.downgrades("0001")) == 2
    lines = report_lines(result)
    assert any(refusals_counted(line, 1) for line in lines), lines


DISCARDS_AT_COMMIT = Rev(
    "0001",
    upgrade="\n".join(
        [
            sql("create table items (id integer primary key, name text)"),
            sql("create table kept (id integer primary key)"),
            sql(
                "create function discard() returns trigger language plpgsql as $$ begin"
                " delete from items where id = new.id; return null; end $$"
            ),
            sql(
                "create constraint trigger discard after insert on items"
                " deferrable initially deferred for each row execute function discard()"
            ),
        ]
    ),
    downgrade=_guarded("kept")
    + "\n".join(
        [
            sql("drop trigger discard on items"),
            sql("drop function discard()"),
            sql("drop table items"),
            sql("drop table kept"),
        ]
    ),
    file="0001_discards.py",
)


def test_a_row_a_deferred_trigger_deleted_at_the_commit_is_counted_gone_and_does_not_fail(
    with_urls: pytest.Pytester,
) -> None:
    """``kept`` makes the downgrade refuse; the cleanup then finds the row of ``items`` already
    gone, and goes on."""
    project = stairway_suite(with_urls, (DISCARDS_AT_COMMIT,))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.downgrades("0001")) == 2


def _says_gone(text: str, number: int) -> bool:
    """The text says ``number`` rows were already gone."""
    return bool(
        re.search(rf"\b{number}\b[^\n]{{0,60}}\bgone\b|\bgone\b[^\n]{{0,60}}\b{number}\b", text)
    )


def _stuck(*tables: str) -> Rev:
    """A revision that creates ``tables`` (``items`` deletes its own row once inserted) and whose
    downgrade always raises."""
    statements = {
        "items": [
            sql("create table items (id integer primary key)"),
            sql(
                "create function discard() returns trigger language plpgsql as $$ begin"
                " delete from items where id = new.id; return null; end $$"
            ),
            sql(
                "create trigger discard after insert on items"
                " for each row execute function discard()"
            ),
        ],
        "kept": [sql("create table kept (id integer primary key)")],
    }
    return Rev(
        "stuck",
        upgrade="\n".join(line for name in tables for line in statements[name]),
        downgrade="raise RuntimeError('this cannot be undone')",
        file="0001_stuck.py",
    )


@pytest.mark.parametrize(
    "tables", [("items",), ("items", "kept")], ids=["all of its rows", "some of its rows"]
)
def test_the_failure_after_the_third_attempt_says_how_many_rows_were_already_gone(
    with_urls: pytest.Pytester, tables: tuple[str, ...]
) -> None:
    stairway_suite(with_urls, (_stuck(*tables),))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "stuck", "0001_stuck.py")
    assert "this cannot be undone" in text
    assert _says_gone(text, 1), text


def _counting_kids(events: str) -> Rev:
    """A child whose trigger (on ``events``) keeps a counter in its parent's row; the downgrade
    refuses while either holds a row."""
    return Rev(
        "0001",
        upgrade="\n".join(
            [
                sql("create table parents (id integer primary key, kids integer)"),
                sql(
                    "create table kids (id integer primary key,"
                    " parent_id integer not null references parents (id))"
                ),
                sql(
                    "create function count_kids() returns trigger language plpgsql as $$ begin"
                    " if tg_op = 'INSERT' then update parents set kids = coalesce(kids, 0) + 1"
                    " where id = new.parent_id; return new;"
                    " else update parents set kids = coalesce(kids, 0) - 1"
                    " where id = old.parent_id; return old; end if; end $$"
                ),
                sql(
                    f"create trigger count_kids after {events} on kids"
                    " for each row execute function count_kids()"
                ),
            ]
        ),
        downgrade=_guarded("kids", "parents")
        + "\n".join(
            [
                sql("drop trigger count_kids on kids"),
                sql("drop function count_kids()"),
                sql("drop table kids"),
                sql("drop table parents"),
            ]
        ),
        file="0001_counting_kids.py",
    )


@pytest.mark.parametrize("events", ["insert or delete", "delete"])
def test_a_child_whose_deleting_rewrites_its_parent_does_not_fail_the_cleanup(
    with_urls: pytest.Pytester, events: str
) -> None:
    project = stairway_suite(with_urls, (_counting_kids(events),))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.downgrades("0001")) == 2, "refused once, passed once"
    lines = report_lines(result)
    assert any(refusals_counted(line, 1) for line in lines), lines


KEYLESS_FAMILY = Rev(
    "0001",
    upgrade="\n".join(
        [
            sql("create table people (name text)"),
            sql("create table staff (badge text) inherits (people)"),
        ]
    ),
    downgrade=_guarded("people") + sql("drop table staff") + "\n" + sql("drop table people"),
    file="0001_keyless_family.py",
)


def test_a_keyless_parent_and_child_filled_together_are_both_cleaned_after_a_refusal(
    with_urls: pytest.Pytester,
) -> None:
    """Both tables get a row at the same address in their own files. Nothing moved either, so the
    delete of the parent's row must leave the child's row to its own delete."""
    project = stairway_suite(with_urls, (KEYLESS_FAMILY,))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert len(project.downgrades("0001")) == 2
    lines = report_lines(result)
    assert any(refusals_counted(line, 1) for line in lines), lines


DIVERTED = Rev(
    "0001",
    upgrade="\n".join(
        [
            sql("create table accounts (id integer primary key)"),
            sql("create table shadow (id integer primary key)"),
            sql(
                "create rule divert as on delete to accounts"
                " do instead delete from shadow where id = old.id"
            ),
        ]
    ),
    downgrade=_guarded("accounts") + sql("drop table accounts") + "\n" + sql("drop table shadow"),
    file="0001_diverted.py",
)


def test_a_rule_that_deletes_from_another_table_instead_fails_the_cleanup_naming_the_table(
    with_urls: pytest.Pytester,
) -> None:
    """The check's keyed row is still in ``accounts`` after its delete, so the next attempt cannot
    be judged on the rows it assumes gone."""
    stairway_suite(with_urls, (DIVERTED,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_diverted.py")
    assert re.search(r"\bpublic\.accounts\b", text), text


# --- 21: a row the product's trigger added points at the fill's rows ------------------------------


def _logging(*, cascade: bool, downgrade: str, down_header: str = "") -> Rev:
    """``posts`` and a ``history`` table pointing at it, and a trigger of the product that adds a
    ``history`` row for every post: a row the check did not put in. ``cascade`` says whether the
    key lets a delete of a post take that row along; ``downgrade`` is the downgrade's start."""
    on_delete = " on delete cascade" if cascade else ""
    return Rev(
        "0001",
        upgrade="\n".join(
            [
                sql("create table posts (id integer primary key)"),
                sql(
                    "create table history (id serial primary key,"
                    f" post_id integer not null references posts (id){on_delete})"
                ),
                sql(
                    "create function log_post() returns trigger language plpgsql as $$ begin"
                    " insert into history (post_id) values (new.id); return null; end $$"
                ),
                sql(
                    "create trigger log_post after insert on posts"
                    " for each row execute function log_post()"
                ),
            ]
        ),
        downgrade=downgrade
        + "\n".join(
            [
                sql("drop trigger log_post on posts"),
                sql("drop function log_post()"),
                sql("drop table history"),
                sql("drop table posts"),
            ]
        ),
        header=down_header,
        file="0001_logging.py",
    )


@pytest.mark.parametrize(
    "cascade", [False, True], ids=["a key that does not cascade", "a key that cascades"]
)
def test_a_row_a_trigger_added_that_points_at_the_fills_row_does_not_fail_the_cleanup(
    with_urls: pytest.Pytester, cascade: bool
) -> None:
    """With a plain key the delete of the post is refused by the history row the check did not
    put in; the walk empties the tables instead, and with a cascading key the delete just works."""
    chain = _logging(cascade=cascade, downgrade=_guarded("posts"))
    stairway_suite(with_urls, (chain,))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    lines = report_lines(result)
    assert any(refusals_counted(line, 1) for line in lines), lines


def test_the_failure_of_a_downgrade_that_always_refuses_says_why_the_rows_were_left_in_place(
    with_urls: pytest.Pytester,
) -> None:
    chain = _logging(cascade=False, downgrade="raise RuntimeError('this cannot be undone')\n")
    stairway_suite(with_urls, (chain,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_logging.py")
    assert "this cannot be undone" in text
    assert re.search(r"(?i)left in place", text), "the fill's rows were not removed"
    assert "history_post_id_fkey" in text, "and the key the database reported says why"
    assert re.search(r"(?i)empt\w*[^\n]*public\.posts", text), "and the tables emptied"
    assert "public.history" in text


HISTORY_EARLIER = (
    _logging(cascade=False, downgrade="", down_header=KEPT),
    Rev(
        "adds_note",
        ("0001",),
        upgrade=sql("alter table posts add column note text"),
        downgrade=_guarded("posts") + sql("alter table posts drop column note"),
        file="0002_note.py",
    ),
)


def test_a_history_table_of_an_earlier_revision_is_emptied_with_the_refusing_revisions_table(
    with_urls: pytest.Pytester,
) -> None:
    """Only ``posts`` belongs to the second revision. ``history`` points at it, so the second
    stage empties it too, and the walk goes on, with both filled again for the next revision."""
    chain = (*HISTORY_EARLIER, probe_rev("0003", ("adds_note",), "history", "posts"))
    project = stairway_suite(with_urls, chain)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    lines = report_lines(result)
    assert any(refusals_counted(line, 1) for line in lines), lines
    assert all(rows for rows in project.rows("posts", "0003")), "filled again"
    assert all(rows for rows in project.rows("history", "0003")), "filled again"


def test_a_later_failure_names_the_history_table_the_walk_emptied_with_the_posts(
    with_urls: pytest.Pytester,
) -> None:
    explodes = Rev("explodes", ("adds_note",), upgrade=sql("select 1/0"), file="0003_explodes.py")
    stairway_suite(with_urls, (*HISTORY_EARLIER, explodes))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "upgrade", "explodes", "0003_explodes.py")
    assert "adds_note" in text, "the revision at which the walk emptied tables"
    assert "public.posts" in text
    assert "public.history" in text


# --- 21: a back pointer a trigger keeps from one fill row to another ------------------------------

BACK_POINTER = "\n".join(
    [
        sql("create table docs (id integer primary key, current_rev_id integer)"),
        sql(
            "create table revs (id integer primary key,"
            " doc_id integer not null references docs (id))"
        ),
        sql(
            "alter table docs add constraint docs_current_rev_fkey"
            " foreign key (current_rev_id) references revs (id)"
        ),
        sql(
            "create function point_back() returns trigger language plpgsql as $$ begin"
            " update docs set current_rev_id = new.id where id = new.doc_id; return null; end $$"
        ),
        sql(
            "create trigger point_back after insert on revs"
            " for each row execute function point_back()"
        ),
    ]
)
UNDO_BACK_POINTER = "\n".join(
    [
        sql("drop trigger point_back on revs"),
        sql("drop function point_back()"),
        sql("drop table docs, revs"),
    ]
)


def _back_pointer(downgrade: str) -> Rev:
    return Rev(
        "0001",
        upgrade=BACK_POINTER,
        downgrade=downgrade + UNDO_BACK_POINTER,
        file="0001_back_pointer.py",
    )


def test_a_back_pointer_a_trigger_keeps_through_a_plain_key_does_not_fail_the_cleanup(
    with_urls: pytest.Pytester,
) -> None:
    """Removing the rows one by one fails on either key; the walk empties the tables instead."""
    stairway_suite(with_urls, (_back_pointer(_guarded("docs", "revs")),))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    lines = report_lines(result)
    assert any(refusals_counted(line, 1) for line in lines), lines


def test_the_failure_after_a_back_pointer_names_the_key_and_claims_no_other_cause(
    with_urls: pytest.Pytester,
) -> None:
    chain = _back_pointer("raise RuntimeError('this cannot be undone')\n")
    stairway_suite(with_urls, (chain,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_back_pointer.py")
    assert "this cannot be undone" in text
    assert re.search(r"(?i)left in place", text), "the fill's rows were not removed"
    assert re.search(r"docs_current_rev_fkey|revs_doc_id_fkey", text), "the key that blocked them"
    assert not re.search(r"(?i)did not put in|\bpoints? at\b", text), "no cause that was not seen"


# --- 21: the second stage fails after the first was skipped ---------------------------------------

APPEND_ONLY_JOURNAL = (
    Rev(
        "0001",
        upgrade="\n".join(
            [
                sql("create table posts (id integer primary key)"),
                sql(
                    "create table journal (id serial primary key,"
                    " post_id integer not null references posts (id))"
                ),
                sql(
                    "create function write_journal() returns trigger language plpgsql as $$ begin"
                    " insert into journal (post_id) values (new.id); return null; end $$"
                ),
                sql(
                    "create trigger write_journal after insert on posts"
                    " for each row execute function write_journal()"
                ),
                sql(
                    "create function keep_journal() returns trigger language plpgsql as $$ begin"
                    " raise exception 'the journal is append-only'; end $$"
                ),
                sql(
                    "create trigger journal_no_delete before delete on journal"
                    " for each row execute function keep_journal()"
                ),
                sql(
                    "create trigger journal_no_truncate before truncate on journal"
                    " for each statement execute function keep_journal()"
                ),
            ]
        ),
        downgrade="\n".join(
            [
                sql("drop table journal"),
                sql("drop table posts"),
                sql("drop function write_journal()"),
                sql("drop function keep_journal()"),
            ]
        ),
        header=KEPT,
        file="0001_journal.py",
    ),
    Rev(
        "adds_note",
        ("0001",),
        upgrade=sql("alter table posts add column note text"),
        downgrade=_guarded("posts") + sql("alter table posts drop column note"),
        file="0002_note.py",
    ),
)


def test_emptying_that_fails_after_the_first_stage_was_skipped_says_what_happened_and_why(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, APPEND_ONLY_JOURNAL)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "adds_note", "0002_note.py")
    assert re.search(r"(?i)left in place", text), "the fill's rows were not removed"
    assert "journal_post_id_fkey" in text, "and why"
    assert "the journal is append-only" in text, "emptying failed with the journal's error"
    (line,) = summary_lines_of(result)
    assert refusals_counted(line, 1), line
    assert not re.search(r"(?i)\b(?:again|twice|third|three)\b", text), "one attempt was made"


# --- 22: a downgrade that changes something and then raises ---------------------------------------

LEAKS = (
    "import os\n"
    "import psycopg\n"
    "with psycopg.connect(os.environ['DATABASE_URL'], autocommit=True) as other:\n"
    "    other.execute({statement!r})\n"
    "raise RuntimeError('refusing after a side effect')"
)


@pytest.mark.parametrize(
    ("statement", "named"),
    [
        ("create table leaked (id integer)", "leaked"),
        ("insert into widgets (id) values (999999)", "public.widgets"),
    ],
    ids=["the schema", "the rows"],
)
def test_a_downgrade_that_raises_after_changing_something_fails_saying_what_changed(
    with_urls: pytest.Pytester, statement: str, named: str
) -> None:
    leaky = Rev(
        "leaky",
        upgrade=sql("create table widgets (id integer primary key)"),
        downgrade=LEAKS.format(statement=statement),
        file="0001_leaky.py",
    )
    stairway_suite(with_urls, (leaky,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "leaky", "0001_leaky.py")
    assert named in text, "what changed before it refused"
    assert "refusing after a side effect" in text


# --- 23: a downgrade that cannot be made to pass --------------------------------------------------


def test_a_downgrade_that_still_raises_on_emptied_tables_fails_with_its_error_after_three_tries(
    with_urls: pytest.Pytester,
) -> None:
    stuck = Rev(
        "stuck",
        upgrade=sql("create table widgets (id integer primary key)"),
        downgrade="raise RuntimeError('this cannot be undone')",
        file="0001_stuck.py",
    )
    project = stairway_suite(with_urls, (stuck,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "stuck", "0001_stuck.py")
    assert "this cannot be undone" in text
    assert len(project.downgrades("stuck")) == 3, "as it was, after the rows, after the tables"


def test_the_failure_after_the_third_attempt_says_what_each_cleanup_did(
    with_urls: pytest.Pytester,
) -> None:
    stuck = Rev(
        "stuck",
        upgrade=sql("create table widgets (id integer primary key)"),
        downgrade="raise RuntimeError('this cannot be undone')",
        file="0001_stuck.py",
    )
    stairway_suite(with_urls, (stuck,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert "this cannot be undone" in text
    assert re.search(r"remov\w*[^\n]*public\.widgets", text), "the rows of the last fill"
    assert re.search(r"empt\w*[^\n]*public\.widgets", text), "the revision's table"
    assert "nothing to remove" not in text, "the fill put a row in"
    assert "nothing to empty" not in text, "the revision created a table"


def test_when_the_fill_put_in_no_rows_and_the_revision_changed_no_table_the_failure_says_so(
    with_urls: pytest.Pytester,
) -> None:
    """The second revision changes no table and every table holds a row already, so the fill adds
    none: the first cleanup has nothing to remove and the second nothing to empty."""
    stuck = Rev(
        "stuck",
        ("0001",),
        upgrade="pass",
        downgrade="raise RuntimeError('this cannot be undone')",
        file="0002_stuck.py",
    )
    project = stairway_suite(with_urls, (WIDGETS, stuck))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "stuck", "0002_stuck.py")
    assert "this cannot be undone" in text
    assert "nothing to remove" in text
    assert "nothing to empty" in text
    assert len(project.downgrades("stuck")) == 3, "the attempts were made all the same"


def test_a_revision_without_a_downgrade_function_fails_before_any_attempt(
    with_urls: pytest.Pytester,
) -> None:
    bare = Rev(
        "bare_upgrade",
        upgrade=sql("create table widgets (id integer primary key)"),
        no_downgrade=True,
        file="0001_bare.py",
    )
    project = stairway_suite(with_urls, (bare,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "bare_upgrade", "0001_bare.py")
    assert re.search(
        r"\bno\b[^\n]{0,60}\bdowngrade|downgrade[^\n]{0,40}\b(?:missing|not defined)", text
    ), text
    assert "AttributeError" not in text, "it was not attempted"
    assert len(project.events("upgrade", "bare_upgrade")) == 1


def test_a_downgrade_that_does_nothing_is_legal_for_a_data_only_revision_that_follows_a_chain(
    with_urls: pytest.Pytester,
) -> None:
    rows = data_rev(
        "0002",
        ("0001",),
        "insert into widgets (id, name) values (900002, 'x') on conflict do nothing",
    )
    stairway_suite(with_urls, (WIDGETS, rows))

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
