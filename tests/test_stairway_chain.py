"""The stairway on whole chains: what passes, and the first two ways a revision can be wrong.

The stairway upgrades every revision with rows in the tables, downgrades it, and upgrades it again,
comparing the schema at each step. A revision whose downgrade drops what the check put in is a
failure, so the chains here that pass have downgrades that refuse while such data is present
(``alembic_projects.table_rev`` and ``column_rev`` write them).

``witness.jsonl`` (see ``alembic_projects``) tells what ran, in which database and in which order.
"""

from __future__ import annotations

import pytest
from alembic_projects import (
    MODELS,
    STAIRWAY_DATABASE,
    Rev,
    assert_counts,
    assert_failed_at,
    column_rev,
    data_rev,
    failures,
    make_suite,
    probe_rev,
    run_stairway,
    seeing,
    sql,
    stairway_suite,
    table_rev,
)
from postgres_server import databases

pytestmark = pytest.mark.integration

# --- 14: a chain that is right --------------------------------------------------------------------

WIDGETS = table_rev(
    "0001", (), "widgets", "id integer primary key, name text not null", file="0001_widgets.py"
)
COLOR = column_rev(
    "0002", ("0001",), "widgets", "color", "text", observe=("widgets",), file="0002_color.py"
)
ORDERS = table_rev(
    "0003",
    ("0002",),
    "orders",
    "id integer primary key, widget_id integer not null references widgets (id), qty integer",
    observe=("widgets",),
    file="0003_orders.py",
)
STATUS = Rev(
    "0004",
    ("0003",),
    upgrade=(
        seeing(("orders",))
        + sql("create type order_status as enum ('new', 'paid')")
        + "\n"
        + sql("alter table orders add column status order_status")
    ),
    downgrade=(
        "refuse_if('select exists (select 1 from orders where status is not null)', 'status')\n"
        + sql("alter table orders drop column status")
        + "\n"
        + sql("drop type order_status")
    ),
    file="0004_status.py",
)
LOOKUPS = table_rev("0005", ("0004",), "lookups", "id serial primary key, label text not null")
SEEDS = data_rev(
    "0006",
    ("0005",),
    "insert into lookups (label) values ('seed a'), ('seed b')",
    "delete from lookups where label in ('seed a', 'seed b')",
    observe=("lookups",),
)
KINDS = table_rev(
    "0007",
    ("0006",),
    "kinds",
    "id serial primary key, label text not null unique",
    seeds=sql("insert into kinds (label) values ('alpha'), ('beta')"),
    kept=2,
)
PROBE = probe_rev("0008", ("0007",), "lookups")
CORRECT = (WIDGETS, COLOR, ORDERS, STATUS, LOOKUPS, SEEDS, KINDS, PROBE)
IDS = [rev.id for rev in CORRECT]
# Every downgrade but the data revision's refuses once: the rows the check put in are there.
ATTEMPTS = {"0001": 2, "0002": 2, "0003": 2, "0004": 2, "0005": 2, "0006": 1, "0007": 2, "0008": 1}


def test_a_chain_with_every_kind_of_revision_passes(with_urls: pytest.Pytester) -> None:
    """A table, a column, a table with a foreign key to it, an enum type, a data migration that
    inserts through a serial key's default, a table created and seeded by one revision, and
    downgrades that refuse while rows the check put in are present."""
    project = stairway_suite(with_urls, CORRECT)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK
    assert [entry.revision for entry in project.events("upgrade")] == [
        revision for revision in IDS for _ in range(2)
    ], "every revision is upgraded, undone and upgraded again, in order"
    assert all(STAIRWAY_DATABASE.match(entry.database) for entry in project.events("upgrade"))
    attempts = {revision: len(project.downgrades(revision)) for revision in IDS}
    assert attempts == ATTEMPTS
    assert not [name for name in databases() if name.endswith("_mig1")]


def test_every_upgrade_runs_with_rows_of_the_earlier_revisions_present(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, CORRECT)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    for revision, table in (("0002", "widgets"), ("0003", "widgets"), ("0004", "orders")):
        seen = project.counts("before", revision)
        assert len(seen) == 2, "the first upgrade and the second"
        assert all(counts[table] >= 1 for counts in seen), (revision, seen)
    for revision in ("0006",):
        assert all(counts["lookups"] >= 1 for counts in project.counts("before", revision))


def test_a_data_migration_inserts_through_a_serial_default_beside_the_checks_own_row(
    with_urls: pytest.Pytester,
) -> None:
    """The check leaves a serial key to the database, so the seeds' keys do not collide with it."""
    project = stairway_suite(with_urls, CORRECT)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    rows = project.rows("lookups", "0008")[0]
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids)) >= 3
    assert {"seed a", "seed b"} <= {row["label"] for row in rows}


# --- 15: two bases, a branch, a merge, and depends_on ---------------------------------------------

BASE_ONE = table_rev("base_one", (), "parents", "id integer primary key", file="0001_one.py")
BASE_TWO = table_rev("base_two", (), "others", "id integer primary key", file="0001_two.py")
BRANCH_A = column_rev("branch_a", ("base_one",), "parents", "left_side", "text", file="0002_a.py")
BRANCH_B = column_rev("branch_b", ("base_one",), "parents", "right_side", "text", file="0002_b.py")
JOINED = table_rev(
    "joined",
    ("branch_a", "branch_b"),
    "children",
    "id integer primary key, parent_id integer references parents (id)",
    file="0003_joined.py",
)
OTHER_NEXT = column_rev("other_next", ("base_two",), "others", "note", "text", file="0002_n.py")
# ``links`` comes down from the first base's side and names the second base's side in depends_on:
# Alembic applies ``other_next`` first, and (as depends_on does not join heads) a merge joins both.
LINKS = table_rev(
    "links",
    ("joined",),
    "links",
    "parent_id integer references parents (id), other_id integer references others (id)",
    depends=("other_next",),
    file="0004_links.py",
)
ALL_DONE = table_rev(
    "all_done", ("links", "other_next"), "summary", "id integer primary key", file="0005_done.py"
)
BRANCHED = (BASE_ONE, BASE_TWO, BRANCH_A, BRANCH_B, OTHER_NEXT, JOINED, LINKS, ALL_DONE)


def test_two_bases_a_branch_and_a_merge_pass_each_undone_on_its_own(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, BRANCHED)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    for rev in BRANCHED:
        first, second = project.events("upgrade", rev.id)
        assert first.data["versions"] is not None
        assert first.data["versions"] == second.data["versions"], (
            f"the version table after the undo of {rev.id} is what it was before the revision"
        )
    joined = project.events("upgrade", "joined")[0].data["versions"]
    assert {"branch_a", "branch_b"} <= set(joined), "the merge comes after both of its parents"


def test_a_revision_is_walked_after_the_revisions_it_depends_on(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, BRANCHED)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    order = [entry.revision for entry in project.events("upgrade")]
    assert order.index("other_next") < order.index("links"), "depends_on is applied first"
    assert order.index("joined") < order.index("links")
    assert order.index("links") < order.index("all_done") > order.index("other_next")
    before = project.events("upgrade", "links")[0].data["versions"]
    assert "other_next" in before, "a dependency is part of the state the revision started from"


def test_a_dependency_stays_applied_when_the_revision_that_names_it_is_undone(
    with_urls: pytest.Pytester,
) -> None:
    """After ``links`` is undone and upgraded again, ``other_next`` was still there to be seen."""
    project = stairway_suite(with_urls, BRANCHED)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    first, second = project.events("upgrade", "links")
    assert "other_next" in first.data["versions"]
    assert "other_next" in second.data["versions"]


def test_two_heads_do_not_stop_the_stairway(with_urls: pytest.Pytester) -> None:
    """The tests of the check are independent: the stairway walks a chain ``one_head`` fails."""
    heads = (
        WIDGETS,
        column_rev("left_head", ("0001",), "widgets", "left_side", "text", file="0002_left.py"),
        column_rev("right_head", ("0001",), "widgets", "right_side", "text", file="0002_right.py"),
    )
    project = stairway_suite(with_urls, heads)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    walked = {entry.revision for entry in project.events("upgrade")}
    assert walked == {"0001", "left_head", "right_head"}


# --- 16: an upgrade that fails because rows are present -------------------------------------------

NOT_NULL = Rev(
    "needs_size",
    ("0001",),
    upgrade=sql("alter table widgets add column size integer not null"),
    downgrade=sql("alter table widgets drop column size"),
    file="0002_needs_size.py",
)
AFTER_IT = (
    data_rev("after_one", ("needs_size",), "select 1", file="0003_after_one.py"),
    data_rev("after_two", ("after_one",), "select 1", file="0004_after_two.py"),
)
MODELS_WITH_SIZE = MODELS.replace(
    'Column("name", Text, nullable=False),',
    'Column("name", Text, nullable=False),\n    Column("size", Integer, nullable=False),',
)


def test_an_upgrade_that_fails_because_rows_are_present_fails_with_the_databases_error(
    with_urls: pytest.Pytester,
) -> None:
    """``models_match`` applies the same chain to empty tables and passes: only a row exposes it."""
    make_suite(with_urls, (WIDGETS, NOT_NULL), models=MODELS_WITH_SIZE)

    result = with_urls.runpytest_subprocess()

    assert_counts(result, passed=3, failed=1)
    text = failures(result)
    assert_failed_at(text, "upgrade", "needs_size", "0002_needs_size.py")
    assert "widgets" in text
    assert "null" in text.lower(), "the database's own error"


def test_a_failed_upgrade_names_the_revisions_after_it_that_were_not_checked(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, (WIDGETS, NOT_NULL, *AFTER_IT))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "upgrade", "needs_size", "0002_needs_size.py")
    assert "after_one" in text
    assert "after_two" in text


# --- 18: a second upgrade that is not the first ---------------------------------------------------

STAMPED = Rev(
    "stamped",
    ("0001",),
    upgrade=(
        "import time\n"
        "stamp = str(time.time_ns())\n"
        "op.add_column('widgets', sa.Column('stamp', sa.Text(), server_default=stamp))"
    ),
    downgrade=(
        "refuse_if('select exists (select 1 from widgets where stamp is not null)', 'stamp')\n"
        "op.drop_column('widgets', 'stamp')"
    ),
    file="0002_stamped.py",
)
ONCE = Rev(
    "once_only",
    ("0001",),
    upgrade=(
        "import pathlib\n"
        "flag = pathlib.Path('upgraded_once.flag')\n"
        "if flag.exists():\n"
        "    raise RuntimeError('this revision was upgraded before')\n"
        "flag.write_text('x')\n" + sql("create table gadgets (id integer primary key)")
    ),
    downgrade=(
        "refuse_if('select exists (select 1 from gadgets)', 'gadgets')\n"
        + sql("drop table gadgets")
    ),
    file="0002_once_only.py",
)


def test_a_default_computed_when_the_upgrade_ran_fails_the_second_upgrade(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, (WIDGETS, STAMPED))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "re-upgrade", "stamped", "0002_stamped.py")
    assert "stamp" in text, "the differing lines name the column"


def test_a_second_upgrade_that_raises_fails_with_its_error(with_urls: pytest.Pytester) -> None:
    project = stairway_suite(with_urls, (WIDGETS, ONCE))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "re-upgrade", "once_only", "0002_once_only.py")
    assert "this revision was upgraded before" in text
    assert len(project.events("upgrade", "once_only")) == 2


def test_the_same_chain_without_the_planted_defect_passes_the_second_upgrade(
    with_urls: pytest.Pytester,
) -> None:
    fixed = Rev(
        "stamped",
        ("0001",),
        upgrade=STAMPED.upgrade.replace("str(time.time_ns())", "'a fixed default'"),
        downgrade=STAMPED.downgrade,
        file="0002_stamped.py",
    )
    stairway_suite(with_urls, (WIDGETS, fixed))

    result = run_stairway(with_urls)

    assert_counts(result, passed=1)
