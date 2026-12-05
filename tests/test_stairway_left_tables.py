"""Tables the stairway leaves as they were (0.8.1): singletons, keys that need a row nobody gives.

A revision may create a table that admits one row and seed that row: a primary key with a check that
allows one key, a unique index on a constant, an exclusion constraint. The check still tries its row
in every table it fills; where the table holds rows and the database refuses the row on the table's
own key or check, the table is left as it is, and the report names it (S2, S7). A table whose
not-null keys need a new row in such a table is left too (S9), and so is one the product's hook
gives no rows for (S6). Everything else that went wrong still fails step ``rows`` (S3, S4).

A downgrade, the second upgrade and the comparison take the left table in like any other (S8). What
the stairway printed is read from the report: the three sentences of the plan, whole, through
``left_report``.
"""

from __future__ import annotations

import re
from typing import NamedTuple

import pytest
from alembic_projects import (
    LOWER_THE_HANG_FLOOR,
    Project,
    Rev,
    assert_failed_at,
    failures,
    hook_calls,
    hook_conftest,
    probe_rev,
    refusals_counted,
    refusing_rows,
    run_stairway,
    sql,
    stairway_suite,
    summary_lines_of,
)
from left_report import (
    emptied_state,
    hook_line,
    key_line,
    left_lines,
    refused_line,
    stairway_lines,
)

pytestmark = pytest.mark.integration

STATE = "public.app_state"


class Shape(NamedTuple):
    """One way to make a table that admits a single row."""

    create: tuple[str, ...]
    seed: str
    constraint: str
    """The name the database reports when it refuses a second row."""


SHAPES = {
    "a primary key and a check": Shape(
        ("create table app_state (id integer primary key, constraint only_one check (id = 1))",),
        "insert into app_state values (1)",
        "only_one",
    ),
    "a primary key that is deferrable initially deferred": Shape(
        (
            "create table app_state (flag boolean not null,"
            " constraint app_state_flag primary key (flag) deferrable initially deferred,"
            " constraint only_unset check (not flag))",
        ),
        "insert into app_state values (false)",
        "app_state_flag",
    ),
    "a unique index on a constant": Shape(
        (
            "create table app_state (id integer primary key, label text)",
            "create unique index one_row on app_state ((true))",
        ),
        "insert into app_state values (1, 'seeded')",
        "one_row",
    ),
    "an exclusion constraint": Shape(
        (
            "create table app_state (id integer primary key, label text,"
            " constraint one_row exclude using btree ((true) with =))",
        ),
        "insert into app_state values (1, 'seeded')",
        "one_row",
    ),
}
CHECK = SHAPES["a primary key and a check"]
# The shapes whose refusal an emptied table does not repeat: the table is empty, the key is free.
FREE_WHEN_EMPTY = [
    "a primary key that is deferrable initially deferred",
    "a unique index on a constant",
    "an exclusion constraint",
]


def singleton_rev(
    revision: str, down: tuple[str, ...], shape: Shape, *, refusing: bool = False
) -> Rev:
    """A revision that creates ``app_state`` and seeds its one row; the downgrade refuses while the
    table holds rows when ``refusing``, and drops it."""
    guard = refusing_rows("app_state") + "\n" if refusing else ""
    return Rev(
        revision,
        down,
        upgrade="\n".join(sql(statement) for statement in (*shape.create, shape.seed)),
        downgrade=guard + sql("drop table app_state"),
        file=f"{revision}_app_state.py",
    )


def widening_rev(
    revision: str, down: tuple[str, ...], column: str = "note", *, refusing: bool = False
) -> Rev:
    """A revision that adds a column to ``app_state``; its downgrade refuses while the table holds
    rows when ``refusing``, and drops the column."""
    guard = refusing_rows("app_state") + "\n" if refusing else ""
    return Rev(
        revision,
        down,
        upgrade=sql(f"alter table app_state add column {column} text"),
        downgrade=guard + sql(f"alter table app_state drop column {column}"),
        file=f"{revision}_{column}.py",
    )


def _passes(
    suite: pytest.Pytester,
    chain: tuple[Rev, ...],
    *,
    conftest: str = "",
    settings: dict[str, str | list[str]] | None = None,
) -> tuple[Project, pytest.RunResult]:
    project = stairway_suite(suite, chain, settings, conftest=conftest)
    result = run_stairway(suite)
    result.assert_outcomes(passed=1)
    return project, result


def _refusals(result: pytest.RunResult, number: int) -> None:
    (line,) = summary_lines_of(result)
    assert refusals_counted(line, number), line


# --- S8: a singleton the revision seeds, through downgrade and the revisions after it -----------


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize(
    "refusing",
    [False, True],
    ids=["a downgrade that drops the table", "a downgrade that refuses while it holds rows"],
)
def test_a_singleton_the_revision_seeds_passes_the_walk_and_is_named_in_one_line(
    with_urls: pytest.Pytester, shape: str, refusing: bool
) -> None:
    """The first cleanup stage has nothing of the singleton to remove, so a refusing downgrade
    passes only after the second one: two refusals, three attempts."""
    chosen = SHAPES[shape]

    project, result = _passes(with_urls, (singleton_rev("0001", (), chosen, refusing=refusing),))

    assert left_lines(result) == [refused_line(STATE, ["0001"], chosen.constraint)]
    _refusals(result, 2 if refusing else 0)
    assert len(project.downgrades("0001")) == (3 if refusing else 1)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_later_revisions_that_add_columns_to_the_singleton_leave_it_as_it_was_in_one_line(
    with_urls: pytest.Pytester, shape: str
) -> None:
    chosen = SHAPES[shape]
    chain = (
        singleton_rev("0001", (), chosen),
        widening_rev("0002", ("0001",)),
        widening_rev("0003", ("0002",), column="extra"),
    )

    _, result = _passes(with_urls, chain)

    assert left_lines(result) == [refused_line(STATE, ["0001", "0002", "0003"], chosen.constraint)]
    _refusals(result, 0)


def test_a_downgrade_of_the_later_revision_that_drops_the_singletons_data_still_fails(
    with_urls: pytest.Pytester,
) -> None:
    """The table existed before the revision, so its seeded row counts as data the downgrade must
    not drop: it builds the table again, and the row is lost."""
    rebuilds = Rev(
        "0002",
        ("0001",),
        upgrade=sql("alter table app_state add column note text"),
        downgrade="\n".join(
            [sql("drop table app_state"), *(sql(statement) for statement in CHECK.create)]
        ),
        file="0002_note.py",
    )
    stairway_suite(with_urls, (singleton_rev("0001", (), CHECK), rebuilds))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0002", "0002_note.py")
    assert "dropped data" in text
    assert re.search(r"public\.app_state \(\d+ rows\)", text), text


def test_a_check_singleton_the_second_cleanup_stage_emptied_stays_empty_and_has_its_own_line(
    with_urls: pytest.Pytester,
) -> None:
    """The refill after the re-upgrade and every later fill leave it empty: the check refuses any
    id it generates, and the walk emptied the table. The state is the line's own, and 0002 is in
    both lines."""
    chain = (
        singleton_rev("0001", (), CHECK),
        widening_rev("0002", ("0001",), refusing=True),
        probe_rev("0003", ("0002",), "app_state"),
    )
    project, result = _passes(with_urls, chain)

    expected = [
        refused_line(STATE, ["0001", "0002"], "only_one"),
        refused_line(STATE, ["0002", "0003"], "only_one", state=emptied_state("0002")),
    ]
    assert left_lines(result) == expected
    _refusals(result, 2)
    assert project.rows("app_state", "0003") == [[], []], "it stayed empty"
    again = run_stairway(with_urls)
    again.assert_outcomes(passed=1)
    assert left_lines(again) == expected, "the same chain prints the same lines in the same order"


@pytest.mark.parametrize("shape", FREE_WHEN_EMPTY)
def test_a_singleton_the_walk_emptied_takes_the_checks_row_at_the_refill_and_it_stays(
    with_urls: pytest.Pytester, shape: str
) -> None:
    """The key is free once the table is empty, so the refill puts a row in and adds no line; the
    row is there for the revisions after, which judge the table as one that holds rows."""
    chosen = SHAPES[shape]
    chain = (
        singleton_rev("0001", (), chosen),
        widening_rev("0002", ("0001",), refusing=True),
        probe_rev("0003", ("0002",), "app_state"),
    )

    project, result = _passes(with_urls, chain)

    assert left_lines(result) == [refused_line(STATE, ["0001", "0002"], chosen.constraint)]
    _refusals(result, 2)
    rows = project.rows("app_state", "0003")
    assert [len(held) for held in rows] == [1, 1], "the refill's row stays"
    assert rows[0][0]["note"] is not None, "it is the check's row, not the seed (no note)"


@pytest.mark.parametrize("shape", FREE_WHEN_EMPTY)
def test_a_later_revision_that_changes_the_refilled_singleton_leaves_it_as_it_was(
    with_urls: pytest.Pytester, shape: str
) -> None:
    chosen = SHAPES[shape]
    chain = (
        singleton_rev("0001", (), chosen),
        widening_rev("0002", ("0001",), refusing=True),
        widening_rev("0003", ("0002",), column="extra"),
    )

    _, result = _passes(with_urls, chain)

    assert left_lines(result) == [refused_line(STATE, ["0001", "0002", "0003"], chosen.constraint)]
    _refusals(result, 2)


AROUND = Rev(
    "0001",
    upgrade="\n".join(
        [
            sql("create table a_first (id integer primary key)"),
            *(sql(statement) for statement in (*CHECK.create, CHECK.seed)),
            sql("create table z_last (id integer primary key)"),
        ]
    ),
    downgrade=(
        "saw('attempt', 'a_first', 'app_state', 'z_last')\n"
        + "\n".join(refusing_rows(table) for table in ("a_first", "app_state", "z_last"))
        + "\n"
        + "\n".join(sql(f"drop table {table}") for table in ("z_last", "app_state", "a_first"))
    ),
    file="0001_around.py",
)


def test_the_tables_around_a_left_one_keep_their_rows_and_the_first_stage_removes_only_those(
    with_urls: pytest.Pytester,
) -> None:
    """The hook is asked for the seeded singleton as for every table the revision created."""
    project, result = _passes(with_urls, (AROUND,), conftest=hook_conftest("return None"))

    assert project.counts("attempt", "0001") == [
        {"a_first": 1, "app_state": 1, "z_last": 1},
        {"a_first": 0, "app_state": 1, "z_last": 0},
        {"a_first": 0, "app_state": 0, "z_last": 0},
    ], "the fill's rows, then the singleton's seed alone, then nothing"
    _refusals(result, 2)
    assert left_lines(result) == [refused_line(STATE, ["0001"], "only_one")]
    asked = [call["table"] for call in hook_calls(with_urls.path) if call["revision"] == "0001"]
    assert sorted(asked[:3]) == ["public.a_first", STATE, "public.z_last"]
    assert "public.alembic_version" not in asked


def test_with_the_singleton_the_only_table_chosen_the_failure_says_there_was_nothing_to_remove(
    with_urls: pytest.Pytester,
) -> None:
    stuck = Rev(
        "0001",
        upgrade="\n".join(sql(statement) for statement in (*CHECK.create, CHECK.seed)),
        downgrade="raise RuntimeError('this cannot be undone')",
        file="0001_stuck.py",
    )
    stairway_suite(with_urls, (stuck,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_stuck.py")
    assert "this cannot be undone" in text
    assert "nothing to remove" in text, "the fill put in no rows"
    assert re.search(r"empt\w*[^\n]*public\.app_state", text), "the second stage emptied it"


# --- S9: tables whose not-null keys need a row in a table that takes none -----------------------

PROFILE_CHAIN = Rev(
    "0001",
    upgrade="\n".join(
        sql(statement)
        for statement in (
            *CHECK.create,
            CHECK.seed,
            "create table app_state_profile (id integer primary key,"
            " state_id integer not null unique references app_state (id), bio text)",
            "insert into app_state_profile values (1, 1, 'seed')",
        )
    ),
    downgrade=sql("drop table app_state_profile") + "\n" + sql("drop table app_state"),
    file="0001_state.py",
)


def test_a_child_keyed_one_to_one_to_a_seeded_singleton_passes_with_two_lines(
    with_urls: pytest.Pytester,
) -> None:
    """The singleton is refused; the child's key needs a new singleton row, which it does not take.
    The singleton has no second line for the child's attempt."""
    _, result = _passes(with_urls, (PROFILE_CHAIN,))

    assert left_lines(result) == [
        refused_line(STATE, ["0001"], "only_one"),
        key_line("public.app_state_profile", ["0001"], STATE),
    ]


def test_hook_rows_for_that_child_whose_key_still_needs_a_new_row_fail_naming_the_child(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(
        with_urls,
        (PROFILE_CHAIN,),
        conftest=hook_conftest(
            'return [{"bio": "from the hook"}] if table == "public.app_state_profile" else None'
        ),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_state.py")
    assert "public.app_state_profile" in text
    assert "no new row" in text
    assert STATE in text


CHAIN = Rev(
    "0001",
    upgrade="\n".join(
        sql(statement)
        for statement in (
            "create table v_state (id integer primary key, constraint v_only_one check (id = 1))",
            "insert into v_state values (1)",
            "create table u_mid (id integer primary key,"
            " v_id integer not null unique references v_state (id))",
            "insert into u_mid values (1, 1)",
            "create table t_leaf (id integer primary key,"
            " u_id integer not null unique references u_mid (id))",
            "insert into t_leaf values (1, 1)",
        )
    ),
    downgrade="\n".join(sql(f"drop table {name}") for name in ("t_leaf", "u_mid", "v_state")),
    file="0001_chain.py",
)


def test_a_chain_of_keys_names_the_table_at_its_end_and_not_the_one_between(
    with_urls: pytest.Pytester,
) -> None:
    _, result = _passes(with_urls, (CHAIN,))

    assert left_lines(result) == [
        refused_line("public.v_state", ["0001"], "v_only_one"),
        key_line("public.u_mid", ["0001"], "public.v_state"),
        key_line("public.t_leaf", ["0001"], "public.v_state"),
    ]


TWO_KEYS = Rev(
    "0001",
    upgrade="\n".join(
        sql(statement)
        for statement in (
            "create table v1 (id integer primary key, constraint v1_only check (id = 1))",
            "create table v2 (id integer primary key, constraint v2_only check (id = 1))",
            "insert into v1 values (1)",
            "insert into v2 values (1)",
            # The columns and the keys are made b first; the names of the keys sort a first.
            "create table t (id integer primary key,"
            " b_id integer not null unique constraint t_b_fkey references v1 (id),"
            " a_id integer not null unique constraint t_a_fkey references v2 (id))",
            "insert into t values (1, 1, 1)",
        )
    ),
    downgrade="\n".join(sql(f"drop table {name}") for name in ("t", "v2", "v1")),
    file="0001_two_keys.py",
)


def test_a_table_with_keys_to_two_tables_that_take_no_row_names_the_same_one_on_every_run(
    with_urls: pytest.Pytester,
) -> None:
    """The keys are followed in the order of their constraint names: ``t_a_fkey`` first."""
    _, result = _passes(with_urls, (TWO_KEYS,))
    first = left_lines(result)

    assert first[-1] == key_line("public.t", ["0001"], "public.v2")
    assert sorted(first[:-1]) == sorted(
        [
            refused_line("public.v1", ["0001"], "v1_only"),
            refused_line("public.v2", ["0001"], "v2_only"),
        ]
    )
    for _ in range(2):
        again = run_stairway(with_urls)
        again.assert_outcomes(passed=1)
        assert left_lines(again) == first


ENTRIES = Rev(
    "0001",
    upgrade="\n".join(
        sql(statement)
        for statement in (
            "create table catalog (id integer primary key, label text)",
            "create table entries (id integer primary key,"
            " catalog_id integer not null unique references catalog (id), label text)",
            "insert into catalog values (1, 'seed')",
            "insert into entries values (1, 1, 'seed')",
        )
    ),
    downgrade=(
        refusing_rows("catalog", 1)
        + "\n"
        + refusing_rows("entries", 1)
        + "\n"
        + sql("drop table entries")
        + "\n"
        + sql("drop table catalog")
    ),
    file="0001_entries.py",
)


def test_a_parent_the_hook_gave_no_rows_for_at_a_later_revision_only_is_not_named_on_its_own(
    with_urls: pytest.Pytester,
) -> None:
    """At 0002 only ``entries`` is chosen; the hook is asked about ``catalog`` for its key alone and
    gives none: one line, for ``entries``, and none for ``catalog``."""
    widened = Rev(
        "0002",
        ("0001",),
        upgrade=sql("alter table entries add column extra text"),
        downgrade=sql("alter table entries drop column extra"),
        file="0002_extra.py",
    )
    hook = hook_conftest('return [] if revision == "0002" and table == "public.catalog" else None')

    _, result = _passes(with_urls, (ENTRIES, widened), conftest=hook)

    assert left_lines(result) == [key_line("public.entries", ["0002"], "public.catalog")]
    asked = [call["table"] for call in hook_calls(with_urls.path) if call["revision"] == "0002"]
    assert asked == ["public.entries", "public.catalog"]


def test_the_walks_second_stage_empties_parent_and_child_and_the_child_is_left_with_that_state(
    with_urls: pytest.Pytester,
) -> None:
    """The hook never gives a row for the parent. At 0002 the cleanup empties it through CASCADE
    together with the child; at the refill the child, empty, is left because the walk emptied it."""
    seeded = Rev(
        "0001",
        upgrade=ENTRIES.upgrade,
        downgrade=sql("drop table entries") + "\n" + sql("drop table catalog"),
        file="0001_entries.py",
    )
    widened = Rev(
        "0002",
        ("0001",),
        upgrade=sql("alter table catalog add column note text"),
        downgrade=refusing_rows("catalog") + "\n" + sql("alter table catalog drop column note"),
        file="0002_note.py",
    )
    hook = hook_conftest('return [] if table == "public.catalog" else None')

    _, result = _passes(with_urls, (seeded, widened), conftest=hook)

    assert left_lines(result) == [
        hook_line("public.catalog", ["0001", "0002"]),
        key_line("public.entries", ["0001"], "public.catalog"),
        key_line("public.entries", ["0002"], "public.catalog", state=emptied_state("0002")),
    ]
    _refusals(result, 2)


def test_a_child_that_holds_no_rows_and_was_never_emptied_fails_when_its_parent_takes_none(
    with_urls: pytest.Pytester,
) -> None:
    empty = Rev(
        "0001",
        upgrade="\n".join(
            sql(statement)
            for statement in (
                "create table catalog (id integer primary key)",
                "create table entries (id integer primary key,"
                " catalog_id integer not null unique references catalog (id))",
            )
        ),
        downgrade=sql("drop table entries") + "\n" + sql("drop table catalog"),
        file="0001_empty.py",
    )
    stairway_suite(
        with_urls,
        (empty,),
        conftest=hook_conftest('return [] if table == "public.catalog" else None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_empty.py")
    assert "public.entries" in text
    assert "public.catalog" in text
    assert "no new row" in text


# --- S2, S8: a table the walk emptied is told apart by its identity -----------------------------


def test_a_table_built_anew_under_the_name_of_an_emptied_one_fails_when_it_holds_no_rows(
    with_urls: pytest.Pytester,
) -> None:
    """The record of the emptying is by oid: the new ``app_state``, unseeded, is not the one the
    walk emptied at 0002, so its refused row is an error."""
    definition = (
        "create table app_state (id integer primary key, note text,"
        " constraint only_one check (id = 1))"
    )
    rebuilt = Rev(
        "0003",
        ("0002",),
        upgrade=sql("drop table app_state") + "\n" + sql(definition),
        downgrade=sql("drop table app_state") + "\n" + sql(definition),
        file="0003_rebuilt.py",
    )
    chain = (
        singleton_rev("0001", (), CHECK),
        widening_rev("0002", ("0001",), refusing=True),
        rebuilt,
    )
    stairway_suite(with_urls, chain)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0003", "0003_rebuilt.py")
    assert STATE in text
    assert "violates check constraint" in text


def test_two_incarnations_of_a_table_get_their_own_lines_for_the_revisions_that_emptied_them(
    with_urls: pytest.Pytester,
) -> None:
    definition = (
        "create table app_state (id integer primary key, note text,"
        " constraint only_one check (id = 1))"
    )
    rebuilt = Rev(
        "0003",
        ("0002",),
        upgrade="\n".join(
            [sql("drop table app_state"), sql(definition), sql("insert into app_state values (1)")]
        ),
        downgrade=sql("drop table app_state") + "\n" + sql(definition),
        file="0003_rebuilt.py",
    )
    chain = (
        singleton_rev("0001", (), CHECK),
        widening_rev("0002", ("0001",), refusing=True),
        rebuilt,
        widening_rev("0004", ("0003",), column="extra", refusing=True),
        probe_rev("0005", ("0004",), "app_state"),
    )

    _, result = _passes(with_urls, chain)

    assert left_lines(result) == [
        refused_line(STATE, ["0001", "0002", "0003", "0004"], "only_one"),
        refused_line(STATE, ["0002"], "only_one", state=emptied_state("0002")),
        refused_line(STATE, ["0004", "0005"], "only_one", state=emptied_state("0004")),
    ]
    _refusals(result, 4)


# --- S2: tables that are not singletons, chosen as before ---------------------------------------

CODES_SEEDED = Rev(
    "0001",
    upgrade="\n".join(
        sql(statement)
        for statement in (
            "create table codes (id integer primary key, code text not null unique,"
            " constraint code_format check (code ~ '^C-[0-9]+$'))",
            "insert into codes values (1, 'C-1')",
        )
    ),
    downgrade=sql("drop table codes"),
    file="0001_codes.py",
)


def test_a_business_rule_the_generated_value_does_not_meet_leaves_a_table_that_holds_rows(
    with_urls: pytest.Pytester,
) -> None:
    _, result = _passes(with_urls, (CODES_SEEDED,))

    assert left_lines(result) == [refused_line("public.codes", ["0001"], "code_format")]


LEDGER = Rev(
    "0001",
    upgrade="\n".join(
        sql(statement)
        for statement in (
            "create table ledger (id integer primary key, note text,"
            " constraint only_one check (id = 1))",
            "insert into ledger values (1, 'seed')",
        )
    ),
    downgrade=sql("drop table ledger"),
    file="0001_ledger.py",
)
SWAPS_THE_RULE = Rev(
    "0002",
    ("0001",),
    upgrade=sql("alter table ledger drop constraint only_one")
    + "\n"
    + sql("create unique index one_row on ledger ((true))"),
    downgrade=sql("drop index one_row")
    + "\n"
    + sql("alter table ledger add constraint only_one check (id = 1)"),
    file="0002_swaps.py",
)


def test_one_table_refused_on_two_constraints_at_two_revisions_gets_two_lines(
    with_urls: pytest.Pytester,
) -> None:
    _, result = _passes(with_urls, (LEDGER, SWAPS_THE_RULE))

    assert left_lines(result) == [
        refused_line("public.ledger", ["0001"], "only_one"),
        refused_line("public.ledger", ["0002"], "one_row"),
    ]


# --- S3, S4: what still fails -------------------------------------------------------------------

STILL_FAILS = {
    "a domain's check": (
        (
            "create domain mail as text check (value ~ '@')",
            "create table contacts (id integer primary key, address mail)",
            "insert into contacts values (1, 'a@b')",
        ),
        ("drop table contacts", "drop domain mail"),
        "public.contacts",
        "mail",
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
        ("drop table items", "drop function note()", "drop table audit"),
        "public.audit",
        "audit_tag_key",
    ),
    "a row for which no partition is found": (
        (
            "create table logs (id integer, kind text) partition by list (kind)",
            "create table logs_a partition of logs for values in ('a')",
            "insert into logs values (1, 'a')",
        ),
        ("drop table logs",),
        "public.logs",
        "no partition",
    ),
    "an insert a trigger answers with no row": (
        (
            "create table logs (id integer, msg text)",
            "create table logs_2026 () inherits (logs)",
            "create function route() returns trigger language plpgsql as"
            " $$ begin insert into logs_2026 values (new.*); return null; end $$",
            "create trigger route before insert on logs for each row execute function route()",
            "insert into logs_2026 values (1, 'seed')",
        ),
        (
            "drop trigger route on logs",
            "drop function route()",
            "drop table logs_2026",
            "drop table logs",
        ),
        "public.logs",
        "logs",
    ),
}


@pytest.mark.parametrize("name", sorted(STILL_FAILS))
def test_a_refusal_that_is_not_on_the_filled_tables_own_constraint_still_fails_rows(
    with_urls: pytest.Pytester, name: str
) -> None:
    creates, drops, table, text_of_error = STILL_FAILS[name]
    seeded = Rev(
        "0001",
        upgrade="\n".join(sql(statement) for statement in creates),
        downgrade="\n".join(sql(statement) for statement in drops),
        file="0001_seeded.py",
    )
    stairway_suite(with_urls, (seeded,))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0001", "0001_seeded.py")
    assert table in text
    assert text_of_error in text
    assert left_lines(result) == []


# --- S6: the hook's empty list ------------------------------------------------------------------


def test_a_table_the_hook_gives_no_rows_for_is_left_empty_and_named_in_one_line(
    with_urls: pytest.Pytester,
) -> None:
    widgets = Rev(
        "0001",
        upgrade=sql("create table widgets (id integer primary key, name text not null)"),
        downgrade=sql("drop table widgets"),
        file="0001_widgets.py",
    )
    hook = hook_conftest('return [] if table == "public.widgets" else None')

    project, result = _passes(
        with_urls, (widgets, probe_rev("0002", ("0001",), "widgets")), conftest=hook
    )

    assert left_lines(result) == [hook_line("public.widgets", ["0001", "0002"])]
    assert project.rows("widgets", "0002") == [[], []], "nothing was put in"


# --- S7: the report -----------------------------------------------------------------------------


def test_the_lines_come_after_the_other_deviations_and_a_forward_only_revisions_fill_is_printed(
    with_urls: pytest.Pytester,
) -> None:
    flag_state = Rev(
        "0002",
        ("0001",),
        upgrade="\n".join(
            sql(statement)
            for statement in (
                "create table flag_state (id integer primary key,"
                " constraint flag_only_one check (id = 1))",
                "insert into flag_state values (1)",
            )
        ),
        downgrade=sql("drop table flag_state"),
        header='DESTRUCTIVE_DOWNGRADE = "the flag state is not kept by this test"',
        file="0002_flag_state.py",
    )

    _, result = _passes(
        with_urls,
        (singleton_rev("0001", (), CHECK), flag_state),
        settings={"suite_migration_forward_only": ["0001"]},
    )

    lines = stairway_lines(result)
    own = [
        refused_line(STATE, ["0001"], "only_one"),
        refused_line("public.flag_state", ["0002"], "flag_only_one"),
    ]
    assert lines[-2:] == own
    assert len(lines) == 4, "the forward-only line and the declared drop come first"
    assert "0001" in lines[0]
    assert "0002" in lines[1]
    assert left_lines(result) == own


SLEEPS = Rev(
    "sleeping",
    ("0001",),
    upgrade="import time\ntime.sleep(300)",
    file="0002_sleeps.py",
)
HANG_SETTINGS = {"suite_hang_factor": "1", "suite_budgets": "migration=0.5"}
SHORT_HANG = LOWER_THE_HANG_FLOOR.format(floor=5.0, backstop=20.0)
FAILS_LATER = {
    "a table that cannot be filled at the next revision": (
        Rev(
            "0002",
            ("0001",),
            upgrade="\n".join(
                sql(statement)
                for statement in (
                    "create table a_state (id integer primary key,"
                    " constraint a_only_one check (id = 1))",
                    "insert into a_state values (1)",
                    "create table codes (id integer primary key, code text not null unique"
                    " constraint code_format check (code ~ '^C-[0-9]+$'))",
                )
            ),
            downgrade=sql("drop table codes") + "\n" + sql("drop table a_state"),
            file="0002_cannot.py",
        ),
        {},
        "",
    ),
    "a downgrade that cannot be undone": (
        Rev(
            "0002",
            ("0001",),
            downgrade="raise RuntimeError('this cannot be undone')",
            file="0002_stuck.py",
        ),
        {},
        "",
    ),
    "a revision that outlives the hard limit": (SLEEPS, HANG_SETTINGS, SHORT_HANG),
}


@pytest.mark.parametrize("name", sorted(FAILS_LATER))
def test_the_lines_of_the_fills_before_a_failure_are_printed_and_a_failed_fill_adds_none(
    with_urls: pytest.Pytester, name: str
) -> None:
    """At the failing revision ``a_state`` was left and ``codes`` then failed: that fill is rolled
    back, so only the line of 0001 is there."""
    later, settings, conftest = FAILS_LATER[name]
    stairway_suite(
        with_urls, (singleton_rev("0001", (), CHECK), later), settings, conftest=conftest
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    assert left_lines(result) == [refused_line(STATE, ["0001"], "only_one")]
    assert stairway_lines(result) == left_lines(result)


# --- Decided 2: a table the walk emptied stops counting once a fill puts a row into it ---------


CODES = Rev(
    "0001",
    upgrade=sql("create table codes (id integer primary key, code text not null)"),
    downgrade=refusing_rows("codes") + "\n" + sql("drop table codes"),
    file="0001_codes.py",
)
CODES_COLUMN = Rev(
    "0002",
    ("0001",),
    upgrade=sql("alter table codes add column note text"),
    downgrade=refusing_rows("codes") + "\n" + sql("alter table codes drop column note"),
    file="0002_note.py",
)


def _code_format(down: str) -> Rev:
    return Rev(
        "0003",
        (down,),
        upgrade=sql("delete from codes where code !~ '^[A-Z]{3}$'")
        + "\n"
        + sql("alter table codes add constraint code_format check (code ~ '^[A-Z]{3}$')"),
        downgrade=sql("alter table codes drop constraint code_format"),
        file="0003_code_format.py",
    )


@pytest.mark.parametrize(
    "chain",
    [(CODES, _code_format("0001")), (CODES, CODES_COLUMN, _code_format("0002"))],
    ids=["on top of the creating revision alone", "after a revision the walk emptied the table at"],
)
def test_a_table_the_walk_emptied_earlier_and_a_fill_refilled_is_judged_by_its_rows_afresh(
    with_urls: pytest.Pytester, chain: tuple[Rev, ...]
) -> None:
    """0003 deletes the rows that do not meet its new format and adds the check, so the table is
    empty and refuses the check's row. The walk emptied it at 0002 and the refill after that put a
    row back, so it no longer counts as emptied: an empty table that refuses fails ``rows``, with or
    without 0002 in between."""
    stairway_suite(with_urls, chain)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0003", "0003_code_format.py")
    assert "public.codes" in text
    assert "code_format" in text


# --- S9, Decided 3: a table made after the walk emptied the singleton its key points at ---------

CHILD_OF_STATE = Rev(
    "0003",
    ("0002",),
    upgrade=sql(
        "create table child (id integer primary key,"
        " state_id integer not null references app_state (id))"
    ),
    downgrade=sql("drop table child"),
    file="0003_child.py",
)


def test_a_table_created_after_the_walk_emptied_the_singleton_its_key_needs_is_left(
    with_urls: pytest.Pytester,
) -> None:
    """At 0002 the cleanup empties ``app_state`` and its refill is refused on the check, so at
    0003 the new ``child`` has no row to point at and ``app_state`` takes none. In the product the
    seed is there, so ``child`` is left, and its line says the walk emptied the singleton."""
    chain = (
        singleton_rev("0001", (), CHECK),
        widening_rev("0002", ("0001",), refusing=True),
        CHILD_OF_STATE,
    )

    _, result = _passes(with_urls, chain)

    assert left_lines(result) == [
        refused_line(STATE, ["0001", "0002"], "only_one"),
        refused_line(STATE, ["0002", "0003"], "only_one", state=emptied_state("0002")),
        key_line("public.child", ["0003"], STATE, target_emptied_at="0002"),
    ]
    again = run_stairway(with_urls)
    again.assert_outcomes(passed=1)
    assert left_lines(again) == left_lines(result), "the same lines on every run"


def _lost_data_chain(first: tuple[Rev, Rev] | None = None) -> tuple[Rev, ...]:
    """The documented limit: ``app_state`` (``first``: the revisions that create and widen it, a
    seeded singleton by default) is seeded at 0001 and emptied by the walk at 0002;
    ``child`` is created at 0003 with a not-null key to it; 0004's downgrade drops and recreates
    ``child``, which would destroy rows if it had any."""
    recreated = (
        "create table child (id integer primary key,"
        " state_id integer not null references app_state (id))"
    )
    guarded_child = Rev(
        "0003",
        ("0002",),
        upgrade=sql(recreated),
        downgrade=refusing_rows("child") + "\n" + sql("drop table child"),
        file="0003_child.py",
    )
    widened_child = Rev(
        "0004",
        ("0003",),
        upgrade=sql("alter table child add column note text"),
        downgrade=sql("drop table child") + "\n" + sql(recreated),
        file="0004_child_note.py",
    )
    created, widened = first or (
        singleton_rev("0001", (), CHECK),
        widening_rev("0002", ("0001",), refusing=True),
    )
    return (created, widened, guarded_child, widened_child)


def test_a_table_left_for_the_emptied_singleton_is_not_checked_for_lost_data_and_the_line_says_so(
    with_urls: pytest.Pytester,
) -> None:
    """The documented limit. ``child`` is left at 0003 and again at 0004 because the walk emptied
    ``app_state`` at 0002, so it holds no rows; 0004's downgrade drops and recreates it, which
    would destroy rows if it had any, and the walk cannot see that. The chain passes, and the line
    for ``child`` names the emptying and says the table is no longer checked for lost data."""
    _, result = _passes(with_urls, _lost_data_chain())

    assert left_lines(result) == [
        refused_line(STATE, ["0001", "0002"], "only_one"),
        refused_line(STATE, ["0002", "0003", "0004"], "only_one", state=emptied_state("0002")),
        key_line("public.child", ["0003", "0004"], STATE, target_emptied_at="0002"),
    ]
    by_table = {line.split(" was left ")[0]: line for line in left_lines(result)[1:]}
    assert by_table["DEVIATION: stairway: public.app_state"].endswith(
        "; it holds no rows only because of the check's own cleanup: a row it accepts next to the "
        "rows it held, from the hook pytest_suite_migration_rows, keeps the tables keyed to it "
        "checked, and a table that admits a single row has no such row"
    )
    assert by_table["DEVIATION: stairway: public.child"].endswith(
        "as the check's own cleanup emptied it at revision 0002,"
        " so public.child is not checked for lost data at those revisions"
    )
    assert left_lines(result)[0].endswith(
        "; if it can take no more rows, answer [] for it from the hook "
        "pytest_suite_migration_rows, otherwise give a row it accepts"
    ), "before the cleanup the table held rows and the advice is the usual one"


@pytest.mark.parametrize(
    ("answer", "revision", "file"),
    [
        (
            'return [{"id": 1}] if table == "public.app_state" else None',
            "0001",
            "0001_app_state.py",
        ),
        (
            'return [{"id": 1}] if table == "public.app_state" and revision != "0001" else None',
            "0002",
            "0002_note.py",
        ),
    ],
    ids=["a row for app_state at every revision", "the same row from 0002 on"],
)
def test_no_row_the_hook_gives_for_the_emptied_singleton_avoids_the_lost_coverage(
    with_urls: pytest.Pytester, answer: str, revision: str, file: str
) -> None:
    """The row the hook gives collides with the seed while the table still holds it: at 0001 for a
    hook that answers at every revision, at 0002 (before the cleanup) for one that waits. Rows the
    hook gave that the database refuses still fail ``rows`` (S3), naming the table and its key."""
    stairway_suite(with_urls, _lost_data_chain(), conftest=hook_conftest(answer))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", revision, file)
    assert STATE in text
    assert "app_state_pkey" in text


LOOKUP_CHAIN = (
    Rev(
        "0001",
        upgrade=sql(
            "create table app_state (id integer generated by default as identity primary key,"
            " code text not null, constraint code_format check (code ~ '^C-[0-9]+$'))"
        )
        + "\n"
        + sql("insert into app_state (code) values ('C-1')"),
        downgrade=refusing_rows("app_state") + "\n" + sql("drop table app_state"),
        file="0001_app_state.py",
    ),
    widening_rev("0002", ("0001",), refusing=True),
)


def test_a_lookup_table_the_walk_emptied_is_left_and_its_children_are_not_checked_for_lost_data(
    with_urls: pytest.Pytester,
) -> None:
    """A lookup table whose check refuses the generated code, seeded at 0001 and emptied at 0002,
    behaves as the singleton does when the product gives no hook row for it."""
    _, result = _passes(with_urls, _lost_data_chain(LOOKUP_CHAIN))

    assert left_lines(result) == [
        refused_line(STATE, ["0001", "0002"], "code_format"),
        refused_line(STATE, ["0002", "0003", "0004"], "code_format", state=emptied_state("0002")),
        key_line("public.child", ["0003", "0004"], STATE, target_emptied_at="0002"),
    ]


def test_a_hook_row_for_a_lookup_table_keeps_the_tables_keyed_to_it_checked_for_lost_data(
    with_urls: pytest.Pytester,
) -> None:
    """The row the hook gives sits next to the seed, so the refill puts it back and ``child`` gets
    rows again: 0004's downgrade, which drops and recreates ``child``, now fails as lost data."""
    stairway_suite(
        with_urls,
        _lost_data_chain(LOOKUP_CHAIN),
        conftest=hook_conftest(
            'return [{"code": f"C-{serial}"}] if table == "public.app_state" else None'
        ),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0004", "0004_child_note.py")
    assert "dropped data the check put in" in text
    assert re.search(r"public\.child \(\d+ rows?\)", text), text


def test_the_same_chain_fails_when_the_singleton_is_empty_for_a_reason_of_the_chain_itself(
    with_urls: pytest.Pytester,
) -> None:
    """Nothing seeds ``app_state`` and the hook gives no rows for it at any revision, so it is
    empty because of the chain, not the walk: the new ``child`` fails ``rows`` naming it."""
    unseeded = Rev(
        "0001",
        upgrade=sql(CHECK.create[0]),
        downgrade=sql("drop table app_state"),
        file="0001_app_state.py",
    )
    chain = (unseeded, widening_rev("0002", ("0001",)), CHILD_OF_STATE)
    stairway_suite(
        with_urls,
        chain,
        conftest=hook_conftest('return [] if table == "public.app_state" else None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0003", "0003_child.py")
    assert "public.child" in text
    assert "no new row" in text
    assert STATE in text


def test_a_hook_that_gives_no_rows_for_the_singleton_never_leaves_an_empty_child(
    with_urls: pytest.Pytester,
) -> None:
    """The same chain as the one that passes, but the hook answers an empty list for ``app_state``:
    the walk still empties it at 0002, yet it is the hook that declines its row, so the new
    ``child`` fails ``rows`` instead of being left."""
    chain = (
        singleton_rev("0001", (), CHECK),
        widening_rev("0002", ("0001",), refusing=True),
        CHILD_OF_STATE,
    )
    stairway_suite(
        with_urls,
        chain,
        conftest=hook_conftest('return [] if table == "public.app_state" else None'),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "rows", "0003", "0003_child.py")
    assert "public.child" in text
    assert "no new row" in text


# --- S2, S8: tables that inherit or are partitioned ---------------------------------------------


def _created(*statements: str) -> str:
    return "\n".join(sql(statement) for statement in statements)


INHERITING = Rev(
    "0001",
    upgrade=_created(
        "create table ledger (id integer, note text)",
        "create table ledger_one () inherits (ledger)",
        "alter table ledger_one add constraint only_one check (id = 1)",
        "insert into ledger_one (id) values (1)",
    ),
    downgrade=(
        refusing_rows("ledger", 1) + "\n" + _created("drop table ledger_one", "drop table ledger")
    ),
    file="0001_ledger.py",
)
INDEXED_PARENT = Rev(
    "0002",
    ("0001",),
    upgrade=sql("create index ledger_note_idx on ledger (note)"),
    downgrade=refusing_rows("ledger") + "\n" + sql("drop index ledger_note_idx"),
    file="0002_index.py",
)


def test_a_child_the_second_stage_emptied_with_its_parent_is_left_and_the_line_names_the_child(
    with_urls: pytest.Pytester,
) -> None:
    """Only the parent is changed at 0002, so only the parent is in the second stage's list; the
    child it empties with it counts as emptied all the same."""
    chain = (INHERITING, INDEXED_PARENT, probe_rev("0003", ("0002",), "ledger_one"))

    project, result = _passes(with_urls, chain)

    assert left_lines(result) == [
        refused_line("public.ledger_one", ["0001"], "only_one"),
        refused_line(
            "public.ledger_one", ["0002", "0003"], "only_one", state=emptied_state("0002")
        ),
    ]
    assert project.rows("ledger_one", "0003") == [[], []]


PARTITIONED = Rev(
    "0001",
    upgrade=_created(
        "create table ledger (id integer not null, note text) partition by list (id)",
        "create table ledger_one partition of ledger default",
        "alter table ledger_one add constraint only_one check (id = 1)",
        "insert into ledger values (1, null)",
    ),
    downgrade=sql("drop table ledger"),
    file="0001_ledger.py",
)


def test_a_partition_the_second_stage_emptied_leaves_the_root_with_the_partitions_constraint(
    with_urls: pytest.Pytester,
) -> None:
    """A partition is never chosen: the root is, the row is routed into the partition and refused
    on its check, and the line names the root."""
    chain = (PARTITIONED, INDEXED_PARENT, probe_rev("0003", ("0002",), "ledger"))

    project, result = _passes(with_urls, chain)

    assert left_lines(result) == [
        refused_line("public.ledger", ["0001", "0002"], "only_one"),
        refused_line("public.ledger", ["0002", "0003"], "only_one", state=emptied_state("0002")),
    ]
    assert project.rows("ledger", "0003") == [[], []]


# --- S2, S8: a table emptied through an inheriting child and a foreign key ----------------------

INHERITED_KEY = Rev(
    "0001",
    upgrade=_created(
        "create table base (id integer primary key)",
        "create table kid (id integer primary key) inherits (base)",
        "create table app_state (id integer primary key,"
        " constraint only_one check (id = 1),"
        " kid_id integer not null references kid (id))",
        "insert into kid values (1)",
        "insert into app_state values (1, 1)",
    ),
    downgrade=(
        refusing_rows("base")
        + "\n"
        + refusing_rows("app_state")
        + "\n"
        + _created("drop table app_state", "drop table kid", "drop table base")
    ),
    file="0001_inherited_key.py",
)
BASE_RULE = Rev(
    "0002",
    ("0001",),
    upgrade=sql("alter table base add constraint base_positive check (id > 0) no inherit"),
    downgrade=refusing_rows("base") + "\n" + sql("alter table base drop constraint base_positive"),
    file="0002_base_rule.py",
)


def test_a_singleton_the_second_stage_emptied_through_an_inheriting_child_is_left_empty(
    with_urls: pytest.Pytester,
) -> None:
    """``base`` changes at 0002, and truncating it takes ``kid`` with it, and ``app_state`` through
    its key to ``kid``. The refill finds ``app_state`` empty and refused on its check: it counts as
    emptied by the walk."""
    _, result = _passes(with_urls, (INHERITED_KEY, BASE_RULE))

    assert refused_line(STATE, ["0002"], "only_one", state=emptied_state("0002")) in left_lines(
        result
    )
