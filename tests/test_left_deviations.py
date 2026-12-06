"""The report lines for the tables a fill left as they were (S7), built from ``Left`` records alone.

``left_deviations`` takes the records every completed fill appended and gives one line per
``(cause, table, detail, emptied_at, target_emptied_at)``, naming the revisions in the order they
came. The three sentences are those of the plan; ``left_report`` spells them out.
"""

from __future__ import annotations

import pytest
from left_report import emptied_state, hook_line, key_line, refused_line

from suite_policy.migration_check import left_deviations
from suite_policy.row_generator import Left

pytestmark = pytest.mark.unit

STATE = "public.app_state"


def _refused(
    revision: str, table: str = STATE, detail: str = "only_one", emptied_at: str | None = None
) -> Left:
    return Left(revision, table, "refused", detail, emptied_at)


def _key(
    revision: str,
    table: str = "public.app_state_profile",
    target: str = STATE,
    emptied_at: str | None = None,
    target_emptied_at: str | None = None,
) -> Left:
    return Left(revision, table, "key", target, emptied_at, target_emptied_at)


def _hook(revision: str, table: str = "public.widgets") -> Left:
    return Left(revision, table, "hook", "", None)


def test_no_table_left_means_no_line() -> None:
    assert left_deviations([]) == []


def test_a_table_the_database_refused_a_row_for_is_named_with_the_constraint_and_the_advice() -> (
    None
):
    assert left_deviations([_refused("0001")]) == [refused_line(STATE, ["0001"], "only_one")]


def test_a_table_whose_keys_need_a_row_in_a_table_that_takes_none_names_the_target() -> None:
    assert left_deviations([_key("0001")]) == [
        key_line("public.app_state_profile", ["0001"], STATE)
    ]


def test_a_table_the_hook_gave_no_rows_for_is_named_without_a_state_or_a_constraint() -> None:
    assert left_deviations([_hook("0003")]) == [hook_line("public.widgets", ["0003"])]


def test_the_line_says_revision_for_one_and_revisions_for_more() -> None:
    one = left_deviations([_refused("0001")])
    several = left_deviations([_refused("0001"), _refused("0002"), _refused("0004")])

    assert " at revision 0001," in one[0]
    assert several == [refused_line(STATE, ["0001", "0002", "0004"], "only_one")]
    assert " at revisions 0001, 0002, 0004," in several[0]


def test_a_revision_the_fill_and_its_refill_both_left_the_table_at_is_named_once() -> None:
    lines = left_deviations(
        [_refused("0001"), _refused("0001"), _refused("0002"), _refused("0002")]
    )

    assert lines == [refused_line(STATE, ["0001", "0002"], "only_one")]


def test_a_table_the_walk_emptied_reads_with_the_revision_that_emptied_it() -> None:
    lines = left_deviations([_refused("0003", emptied_at="0002")])

    assert lines == [
        refused_line(STATE, ["0003"], "only_one", state=emptied_state("0002")),
    ]
    assert (
        "was left empty, as the check's own cleanup left it at revision 0002 at revision 0003,"
        in (lines[0])
    )


def test_the_states_of_one_table_make_separate_lines_and_the_revision_of_emptying_is_in_both() -> (
    None
):
    records = [
        _refused("0001"),
        _refused("0002"),
        _refused("0002", emptied_at="0002"),
        _refused("0003", emptied_at="0002"),
    ]

    assert left_deviations(records) == [
        refused_line(STATE, ["0001", "0002"], "only_one"),
        refused_line(STATE, ["0002", "0003"], "only_one", state=emptied_state("0002")),
    ]


def test_two_incarnations_emptied_at_different_revisions_are_two_lines() -> None:
    records = [
        _refused("0002", emptied_at="0002"),
        _refused("0003", emptied_at="0002"),
        _refused("0007", emptied_at="0007"),
        _refused("0008", emptied_at="0007"),
    ]

    assert left_deviations(records) == [
        refused_line(STATE, ["0002", "0003"], "only_one", state=emptied_state("0002")),
        refused_line(STATE, ["0007", "0008"], "only_one", state=emptied_state("0007")),
    ]


def test_one_table_refused_on_two_constraints_is_two_lines() -> None:
    records = [_refused("0001", detail="only_one"), _refused("0002", detail="one_row")]

    assert left_deviations(records) == [
        refused_line(STATE, ["0001"], "only_one"),
        refused_line(STATE, ["0002"], "one_row"),
    ]


def test_a_key_line_is_one_per_target_and_a_refused_line_is_one_per_table() -> None:
    profile = "public.app_state_profile"
    records = [
        _key("0001", target="public.one"),
        _key("0002", target="public.two"),
        _refused("0002", table=profile, detail="profile_flag_key"),
        _key("0003", target="public.one"),
    ]

    assert left_deviations(records) == [
        key_line(profile, ["0001", "0003"], "public.one"),
        key_line(profile, ["0002"], "public.two"),
        refused_line(profile, ["0002"], "profile_flag_key"),
    ]


def test_lines_come_in_the_order_each_first_appeared_whatever_their_revisions() -> None:
    records = [
        _refused("0001", table="public.b_state"),
        _hook("0001", table="public.widgets"),
        _refused("0001", table="public.a_state"),
        _refused("0002", table="public.b_state"),
        _hook("0002", table="public.widgets"),
    ]

    assert left_deviations(records) == [
        refused_line("public.b_state", ["0001", "0002"], "only_one"),
        hook_line("public.widgets", ["0001", "0002"]),
        refused_line("public.a_state", ["0001"], "only_one"),
    ]


def test_a_hook_line_and_a_refused_line_for_one_table_are_separate() -> None:
    records = [_hook("0001", table=STATE), _refused("0002")]

    assert left_deviations(records) == [
        hook_line(STATE, ["0001"]),
        refused_line(STATE, ["0002"], "only_one"),
    ]


def test_the_same_records_give_the_same_lines_every_time_and_are_not_changed() -> None:
    records = (
        _refused("0001"),
        _key("0001"),
        _hook("0002"),
        _refused("0003", emptied_at="0002"),
    )

    first = left_deviations(records)
    second = left_deviations(records)

    assert first == second
    assert len(first) == 4
    assert records[0] == _refused("0001"), "the records are read, not rewritten"
    assert all(line.startswith("DEVIATION: stairway: ") for line in first)


# --- the target's emptying: a fifth part of the line's identity ---------------------------------


def test_a_key_line_names_the_revision_whose_cleanup_emptied_the_end_of_the_chain() -> None:
    child = "public.child"

    assert left_deviations([_key("0003", table=child, target_emptied_at="0002")]) == [
        key_line(child, ["0003"], STATE, target_emptied_at="0002")
    ]
    assert left_deviations([_key("0003", table=child, target_emptied_at="0002")])[0].endswith(
        ", as the check's own cleanup emptied it at revision 0002,"
        " so public.child is not checked for lost data at those revisions"
    )


def test_a_key_line_without_an_emptied_target_has_no_suffix() -> None:
    (line,) = left_deviations([_key("0003")])

    assert line.endswith("which public.app_state does not take")


def test_the_tables_own_emptying_and_the_targets_are_told_apart_in_one_line() -> None:
    child = "public.child"
    records = [_key("0003", table=child, emptied_at="0002", target_emptied_at="0001")]

    assert left_deviations(records) == [
        key_line(
            child,
            ["0003"],
            STATE,
            state=emptied_state("0002"),
            target_emptied_at="0001",
        )
    ]


def test_key_records_that_differ_only_in_the_targets_emptying_are_separate_lines() -> None:
    child = "public.child"
    records = [
        _key("0003", table=child),
        _key("0004", table=child, target_emptied_at="0002"),
        _key("0005", table=child),
        _key("0006", table=child, target_emptied_at="0002"),
        _key("0007", table=child, target_emptied_at="0004"),
    ]

    assert left_deviations(records) == [
        key_line(child, ["0003", "0005"], STATE),
        key_line(child, ["0004", "0006"], STATE, target_emptied_at="0002"),
        key_line(child, ["0007"], STATE, target_emptied_at="0004"),
    ]


def test_a_left_record_carries_the_targets_emptying_and_it_defaults_to_none() -> None:
    assert Left("0001", STATE, "refused", "only_one", None).target_emptied_at is None
    assert Left("0003", "public.child", "key", STATE, None, "0002").target_emptied_at == "0002"


def test_the_lost_data_clause_names_the_left_table_and_not_the_end_of_the_chain() -> None:
    (line,) = left_deviations([_key("0003", table="public.other_child", target_emptied_at="0001")])

    assert line.endswith(
        "as the check's own cleanup emptied it at revision 0001,"
        " so public.other_child is not checked for lost data at those revisions"
    )
    assert "so public.app_state is not checked" not in line


# --- what the refused line asks of the product depends on the state ------------------------------


def test_a_refused_line_in_the_as_it_was_state_ends_with_the_usual_advice() -> None:
    (line,) = left_deviations([_refused("0001")])

    assert line.endswith(
        "; if it can take no more rows, answer [] for it from the hook "
        "pytest_suite_migration_rows, otherwise give a row it accepts"
    )


def test_a_refused_line_in_the_emptied_state_says_why_and_never_advises_an_empty_list() -> None:
    (line,) = left_deviations([_refused("0003", emptied_at="0002")])

    assert line.endswith(
        "; it holds no rows only because of the check's own cleanup: a row it accepts next to the "
        "rows it held, from the hook pytest_suite_migration_rows, keeps the tables keyed to it "
        "checked, and a table that admits a single row has no such row"
    )
    assert "answer []" not in line
    assert "otherwise give a row it accepts" not in line


def test_the_two_states_of_one_table_end_differently_in_their_own_lines() -> None:
    first, second = left_deviations([_refused("0001"), _refused("0002", emptied_at="0002")])

    assert "answer [] for it" in first
    assert "only because of the check's own cleanup" in second
    assert "answer []" not in second
