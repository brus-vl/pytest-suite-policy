"""What the stairway says: a failure, the time it took, the interruption, released history, xdist.

A failure shows the step and the error and, for a failed revision, its id and file, the revisions
after it that were not checked, and the tables the walk emptied earlier (31). The budget grows with
the chain (32), the report prints one line of how far the walk got (32, 33), a revision released
before downgrades were required is upgraded and never undone (34), and under xdist each line of
the check is printed once (35).
"""

from __future__ import annotations

import os
import re
import time

import pytest
from alembic_projects import (
    LOWER_THE_HANG_FLOOR,
    SAFE_LINEAR,
    STAIRWAY_DATABASE,
    Rev,
    about,
    assert_counts,
    assert_failed_at,
    column_rev,
    data_rev,
    deviation_lines,
    failures,
    hook_conftest,
    make_suite,
    report_lines,
    run_stairway,
    sleeper,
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
EXPLODES = Rev("explodes", ("0001",), upgrade=sql("select 1/0"), file="0002_explodes.py")


def _is_gone(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.1)
    return False


def _times(line: str) -> list[float]:
    """The times in seconds written in ``line``."""
    return [float(found) for found in re.findall(r"(\d+(?:\.\d+)?)\s*s\b", line)]


# --- 31: what a failure says ----------------------------------------------------------------------


def test_a_failed_downgrade_names_the_revisions_after_it_that_were_not_checked(
    with_urls: pytest.Pytester,
) -> None:
    after = (
        data_rev("after_one", ("0001",), "select 1", file="0002_after_one.py"),
        data_rev("after_two", ("after_one",), "select 1", file="0003_after_two.py"),
    )
    stairway_suite(with_urls, (PLAIN_WIDGETS, *after))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "0001", "0001_widgets.py")
    assert "after_one" in text
    assert "after_two" in text


EMPTIES_WIDGETS = Rev(
    "empties_widgets",
    ("0001",),
    upgrade=sql("alter table widgets add column color text"),
    downgrade=(
        "refuse_if('select exists (select 1 from widgets)', 'widgets holds rows')\n"
        + sql("alter table widgets drop column color")
    ),
    file="0002_empties.py",
)


def test_a_failure_after_the_walk_emptied_tables_names_them_and_the_revision_that_did(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(
        with_urls,
        (
            WIDGETS,
            EMPTIES_WIDGETS,
            Rev(
                "explodes", ("empties_widgets",), upgrade=sql("select 1/0"), file="0003_explodes.py"
            ),
        ),
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "upgrade", "explodes", "0003_explodes.py")
    assert "empties_widgets" in text, "the revision at which the walk emptied a table"
    assert "public.widgets" in text, "and the table"
    assert "division by zero" in text


LEDGER_DOWN = (
    "refuse_if('select exists (select 1 from ledger)', 'ledger holds rows')\n"
    + sql("drop table ledger")
    + "\n"
    + sql("drop function ledger_guard()")
)


def _ledger(body: str) -> Rev:
    """A table whose rows a trigger guards: ``body`` is what the trigger does on a delete."""
    function = (
        f"create function ledger_guard() returns trigger language plpgsql as $$ begin {body} end $$"
    )
    trigger = (
        "create trigger ledger_guard before delete on ledger "
        "for each row execute function ledger_guard()"
    )
    return Rev(
        "keeps_ledger",
        upgrade="\n".join(
            [sql("create table ledger (id integer primary key)"), sql(function), sql(trigger)]
        ),
        downgrade=LEDGER_DOWN,
        file="0001_ledger.py",
    )


def test_a_cleanup_after_a_refusal_that_fails_fails_the_downgrade_saying_so(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, (_ledger("raise exception 'ledger rows may not be deleted';"),))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "keeps_ledger", "0001_ledger.py")
    assert "ledger rows may not be deleted" in text
    assert "public.ledger" in text


def test_a_cleanup_that_finds_fewer_of_its_rows_than_it_put_in_fails_the_downgrade(
    with_urls: pytest.Pytester,
) -> None:
    """A trigger swallows the delete: the row stays, and the next attempt would be misjudged."""
    stairway_suite(with_urls, (_ledger("return null;"),))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert_failed_at(text, "downgrade", "keeps_ledger", "0001_ledger.py")
    assert "public.ledger" in text


# --- 32: the budget, the stale bound, the summary line --------------------------------------------


def test_the_budget_is_the_migration_budget_times_the_number_of_revisions(
    with_urls: pytest.Pytester,
) -> None:
    """Each sleeper is upgraded twice: the walk sleeps about five seconds, over the kind's budget of
    three and inside four times it."""
    chain = (
        WIDGETS,
        sleeper("slow_one", "0001", 0.8),
        sleeper("slow_two", "slow_one", 0.8),
        sleeper("slow_three", "slow_two", 0.8),
    )
    stairway_suite(with_urls, chain, {"suite_budgets": "migration=3"})

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK, report_lines(result)


@pytest.mark.parametrize(("factor", "budget"), [("1", "1.00"), ("2", "2.00")])
def test_the_budget_set_at_setup_follows_the_budget_factor(
    with_urls: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, factor: str, budget: str
) -> None:
    """Two revisions and half a second each: one second, times the factor."""
    monkeypatch.setenv("SUITE_BUDGET_FACTOR", factor)
    stairway_suite(
        with_urls, (WIDGETS, sleeper("slow_one", "0001", 3.0)), {"suite_budgets": "migration=0.5"}
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    lines = report_lines(result)
    assert any("tests over their kind budget" in line for line in lines), lines
    overrun = [line for line in lines if re.match(r"\s+alembic.ini::stairway: ", line)]
    assert len(overrun) == 1, lines
    assert f"budget {budget}s" in overrun[0]


STALE_SETTINGS = {"suite_hang_factor": "1", "suite_budgets": "migration=1"}
QUICK_PHASES = LOWER_THE_HANG_FLOOR.format(floor=10.0, backstop=30.0)
TWO = (WIDGETS, column_rev("0002", ("0001",), "widgets", "color", "text", file="0002_color.py"))


def test_a_walk_that_could_outlive_the_stale_bound_fails_at_setup_naming_the_setting(
    with_urls: pytest.Pytester,
) -> None:
    before = databases()
    stairway_suite(
        with_urls,
        TWO,
        {**STALE_SETTINGS, "suite_database_stale_hours": "0.005"},
        conftest=QUICK_PHASES,
    )

    result = run_stairway(with_urls)

    assert_counts(result, failed=1)
    text = failures(result)
    assert "suite_database_stale_hours" in text
    assert "setup" in text
    assert not [name for name in databases() - before if name.endswith("_mig1")]


def test_a_walk_inside_the_stale_bound_runs(with_urls: pytest.Pytester) -> None:
    stairway_suite(
        with_urls,
        TWO,
        {**STALE_SETTINGS, "suite_database_stale_hours": "0.05"},
        conftest=QUICK_PHASES,
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)


def test_the_report_prints_how_far_the_walk_got_its_time_and_the_slowest_revision(
    with_urls: pytest.Pytester,
) -> None:
    """A revision's time is its whole turn: the slowest here is slow only in its downgrade."""
    chain = (
        WIDGETS,
        sleeper("slow_undo", "0001", 0.0, undo=1.5),
        sleeper("quick_one", "slow_undo", 0.3),
    )
    stairway_suite(with_urls, chain)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    (line,) = summary_lines_of(result)
    assert re.search(r"\b3\s*(?:of|/|out of)\s*3\b", line), line
    assert "slow_undo" in line, "the slowest revision"
    assert "quick_one" not in line
    times = _times(line)
    assert len(times) >= 2, "the stairway's time and the slowest revision's"
    assert max(times) >= 1.5, line


def test_the_summary_is_printed_when_the_walk_fails_and_counts_the_revisions_finished(
    with_urls: pytest.Pytester,
) -> None:
    third = data_rev("after_it", ("explodes",), "select 1", file="0003_after.py")
    stairway_suite(with_urls, (WIDGETS, EXPLODES, third))

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    (line,) = summary_lines_of(result)
    assert re.search(r"\b1\s*(?:of|/|out of)\s*3\b", line), line
    assert "0001" in line, "the only revision that finished is the slowest"


def test_a_setup_that_failed_before_the_walk_started_prints_no_summary(
    with_urls: pytest.Pytester,
) -> None:
    broken = Rev("broken_rev", file="0001_broken.py", header="raise RuntimeError('no import')")
    stairway_suite(with_urls, (broken,))

    result = run_stairway(with_urls)

    assert_counts(result, failed=1)
    assert summary_lines_of(result) == []


# --- 33: a stairway interrupted by its hard limit -------------------------------------------------

HANGS = (
    table_rev(
        "0001",
        (),
        "widgets",
        "id integer primary key",
        file="0001_widgets.py",
        header='DESTRUCTIVE_DOWNGRADE = "kept for the report"',
    ),
    Rev("sleeping", ("0001",), upgrade="import time\ntime.sleep(300)", file="0002_sleeps.py"),
    data_rev("after_it", ("sleeping",), "select 1", file="0003_after.py"),
)
HANG_SETTINGS = {"suite_hang_factor": "1", "suite_budgets": "migration=0.5"}
SHORT_HANG = LOWER_THE_HANG_FLOOR.format(floor=5.0, backstop=20.0)


def test_a_stairway_interrupted_by_its_hard_limit_names_where_it_was_and_ends_the_runner(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, HANGS, HANG_SETTINGS, conftest=SHORT_HANG)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert "sleeping" in text, "the revision in progress"
    assert "upgrade" in text, "and the step"
    assert "0001" in text, "the revision done so far"
    assert re.search(r"\b0001\b[^\n]{0,60}?\d+(?:\.\d+)?\s*s\b", text), "with its time"
    stuck = [entry for entry in project.events("upgrade", "sleeping")]
    assert len(stuck) == 1
    assert stuck[0].database not in databases()
    assert _is_gone(stuck[0].pid), "the runner was left running"


def test_an_interrupted_stairway_still_prints_the_summary_and_the_deviations_recorded(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(with_urls, HANGS, HANG_SETTINGS, conftest=SHORT_HANG)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    (line,) = summary_lines_of(result)
    assert re.search(r"\b1\s*(?:of|/|out of)\s*3\b", line), "only the revision that finished"
    assert len(about(deviation_lines(result), "0001", "kept for the report")) == 1


HOOK_HANGS = SHORT_HANG + hook_conftest(
    'if revision == "0002":\n    time.sleep(300)\nreturn None', prelude="import time"
)


def test_a_hook_that_outlives_the_hard_limit_ends_the_walk_with_where_it_was_not_as_a_hook_error(
    with_urls: pytest.Pytester,
) -> None:
    """The guard's interruption lands inside the hook, in the test's own process: it is the walk
    that was interrupted, in step ``rows`` of the second revision."""
    chain = (
        table_rev("0001", (), "widgets", "id integer primary key", file="0001_widgets.py"),
        table_rev("0002", ("0001",), "gadgets", "id integer primary key", file="0002_gadgets.py"),
        data_rev("0003", ("0002",), "select 1", file="0003_after.py"),
    )
    project = stairway_suite(with_urls, chain, HANG_SETTINGS, conftest=HOOK_HANGS)

    result = run_stairway(with_urls)

    result.assert_outcomes(failed=1)
    text = failures(result)
    assert re.search(r"\bstep rows\b", text), "the step in progress"
    assert "0002" in text, "the revision in progress"
    assert re.search(r"\b0001\b[^\n]{0,60}?\d+(?:\.\d+)?\s*s\b", text), "the one finished, timed"
    assert "0003" in text, "the one not checked"
    assert "ran past its hard limit" in text, "followed by the guard's own message"
    (line,) = summary_lines_of(result)
    assert re.search(r"\b1\s*(?:of|/|out of)\s*3\b", line), line
    runner = project.events("upgrade", "0002")[0]
    assert runner.database not in databases(), "the walk's database is dropped"
    assert _is_gone(runner.pid), "and the runner is not left running"


# --- 34: revisions released before downgrades were required ---------------------------------------

RELEASED = (
    Rev(
        "released_one",
        upgrade=sql("create table widgets (id integer primary key, name text)"),
        downgrade=sql("drop table widgets"),
        file="0001_released_one.py",
    ),
    Rev(
        "released_two",
        ("released_one",),
        upgrade=("saw('before', 'widgets')\n" + sql("alter table widgets add column color text")),
        downgrade=sql("alter table widgets drop column color"),
        file="0002_released_two.py",
    ),
    table_rev(
        "current_one",
        ("released_two",),
        "gadgets",
        "id integer primary key",
        observe=("widgets",),
        file="0003_current_one.py",
    ),
)
FORWARD_ONLY = {"suite_migration_forward_only": ["released_one", "released_two"]}


def test_a_listed_revision_is_upgraded_with_rows_present_filled_and_never_undone(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, RELEASED, FORWARD_ONLY)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert [entry.revision for entry in project.events("upgrade")] == [
        "released_one",
        "released_two",
        "current_one",
        "current_one",
    ], "a listed revision is not upgraded again"
    assert project.downgrades("released_one") == []
    assert project.downgrades("released_two") == []
    assert len(project.downgrades("current_one")) >= 1, "the revision after them is walked"
    assert project.counts("before", "released_two") == [{"widgets": 1}], "rows were present"
    assert [counts["widgets"] for counts in project.counts("before", "current_one")] == [2, 2], (
        "and each listed revision's fill stays for the next upgrade: one row per revision"
    )


def test_each_listed_revision_is_a_deviation_in_the_report(with_urls: pytest.Pytester) -> None:
    stairway_suite(with_urls, RELEASED, FORWARD_ONLY)

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    lines = deviation_lines(result)
    assert len(about(lines, "released_one")) == 1, report_lines(result)
    assert len(about(lines, "released_two")) == 1, report_lines(result)
    assert not about(lines, "current_one")


def test_a_listed_revision_whose_downgrade_would_drop_data_passes_and_is_reported(
    with_urls: pytest.Pytester,
) -> None:
    stairway_suite(
        with_urls,
        (RELEASED[0],),
        {"suite_migration_forward_only": ["released_one"]},
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK
    assert len(about(deviation_lines(result), "released_one")) == 1


def test_a_listed_revision_needs_no_downgrade_function(with_urls: pytest.Pytester) -> None:
    bare = Rev(
        "released_one",
        upgrade=sql("create table widgets (id integer primary key)"),
        no_downgrade=True,
        file="0001_released_one.py",
    )
    stairway_suite(with_urls, (bare,), {"suite_migration_forward_only": ["released_one"]})

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)


A = table_rev("a_rev", (), "alpha", "id integer primary key", file="0001_a.py")
B = table_rev("b_rev", (), "beta", "id integer primary key", file="0001_b.py")
C = table_rev("c_rev", ("a_rev",), "gamma", "id integer primary key", file="0002_c.py")
D = table_rev(
    "d_rev",
    ("c_rev",),
    "delta",
    "id integer primary key",
    depends=("b_rev",),
    file="0003_d.py",
)
M = table_rev("m_rev", ("c_rev", "b_rev"), "mu", "id integer primary key", file="0004_m.py")
HISTORY = (A, B, C, D, M)


@pytest.mark.parametrize(
    ("listed", "named"),
    [
        (["no_such_revision"], ("no_such_revision",)),
        (["a_rev", "a_rev"], ("a_rev",)),
        (["c_rev"], ("c_rev", "a_rev")),
        (["a_rev", "d_rev"], ("d_rev", "c_rev", "b_rev")),
        (["a_rev", "c_rev", "m_rev"], ("m_rev", "b_rev")),
    ],
    ids=[
        "an id that is not a revision",
        "an id listed twice",
        "a revision whose parent is not listed",
        "a revision whose depends_on is not listed",
        "a merge with one parent not listed",
    ],
)
def test_a_list_that_is_not_the_oldest_part_of_the_history_fails_setup_before_anything_runs(
    with_urls: pytest.Pytester, listed: list[str], named: tuple[str, ...]
) -> None:
    before = databases()
    project = stairway_suite(with_urls, HISTORY, {"suite_migration_forward_only": listed})

    result = run_stairway(with_urls)

    result.assert_outcomes(errors=1)
    text = failures(result)
    assert_failed_at(text, "setup")
    assert any(name in text for name in named), "the revision at fault or the one it needs"
    assert project.upgrades() == []
    assert not [name for name in databases() - before if name.endswith("_mig1")]
    assert summary_lines_of(result) == []


def test_a_list_that_is_the_oldest_part_of_a_branched_history_runs(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(
        with_urls, HISTORY, {"suite_migration_forward_only": ["a_rev", "b_rev", "c_rev"]}
    )

    result = run_stairway(with_urls)

    result.assert_outcomes(passed=1)
    for released in ("a_rev", "b_rev", "c_rev"):
        assert len(project.events("upgrade", released)) == 1
    assert len(project.events("upgrade", "d_rev")) == 2
    assert len(project.events("upgrade", "m_rev")) == 2


# --- 35: several processes ------------------------------------------------------------------------

MIXED = (
    Rev(
        "released_one",
        upgrade=sql("create table widgets (id integer primary key, name text)"),
        downgrade=sql("drop table widgets"),
        file="0001_released_one.py",
    ),
    Rev(
        "declares_drop",
        ("released_one",),
        upgrade=sql("create table gadgets (id integer primary key)"),
        downgrade=sql("drop table gadgets"),
        file="0002_declares.py",
        header='DESTRUCTIVE_DOWNGRADE = "gadgets are rebuilt"',
    ),
    table_rev("parts_rev", ("declares_drop",), "parts", "id integer primary key"),
)
MIXED_SETTINGS = {"suite_migration_forward_only": ["released_one"]}


def _printed_once(result: pytest.RunResult, walked: str) -> None:
    lines = deviation_lines(result)
    assert len(about(lines, "released_one")) == 1, report_lines(result)
    assert len(about(lines, "declares_drop", "gadgets are rebuilt")) == 1, report_lines(result)
    summary = summary_lines_of(result)
    assert len(summary) == 1, report_lines(result)
    assert re.search(walked, summary[0]), summary


def test_under_xdist_the_stairway_passes_and_each_of_its_lines_is_printed_once(
    with_urls: pytest.Pytester,
) -> None:
    project = stairway_suite(with_urls, MIXED, MIXED_SETTINGS)

    result = with_urls.runpytest_subprocess(
        "-n", "2", "alembic.ini::one_head", "alembic.ini::stairway"
    )

    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.OK
    _printed_once(result, r"\b3\s*(?:of|/|out of)\s*3\b")
    names = {entry.database for entry in project.upgrades()}
    assert len(names) == 1
    assert STAIRWAY_DATABASE.match(next(iter(names)))
    assert not [name for name in names if name in databases()]


def test_under_xdist_the_whole_check_passes_and_leaves_no_database(
    with_urls: pytest.Pytester,
) -> None:
    project = make_suite(with_urls, SAFE_LINEAR)

    result = with_urls.runpytest_subprocess("-n", "2")

    result.assert_outcomes(passed=4)
    assert result.ret == pytest.ExitCode.OK
    names = {entry.database for entry in project.upgrades()}
    assert {name.rsplit("_", 1)[1] for name in names} == {"mig1", "mig2"}
    assert not [name for name in names if name in databases()]


def test_under_xdist_a_failing_stairway_prints_its_lines_once_and_counts_what_finished(
    with_urls: pytest.Pytester,
) -> None:
    chain = (MIXED[0], MIXED[1], Rev("explodes", ("declares_drop",), upgrade=sql("select 1/0")))
    stairway_suite(with_urls, chain, MIXED_SETTINGS)

    result = with_urls.runpytest_subprocess(
        "-n", "2", "alembic.ini::one_head", "alembic.ini::stairway"
    )

    result.assert_outcomes(passed=1, failed=1)
    _printed_once(result, r"\b[12]\s*(?:of|/|out of)\s*3\b")


def test_under_xdist_an_interrupted_stairway_prints_its_lines_once(
    with_urls: pytest.Pytester,
) -> None:
    chain = (
        MIXED[0],
        MIXED[1],
        Rev(
            "sleeping",
            ("declares_drop",),
            upgrade="import time\ntime.sleep(300)",
            file="0003_sleeps.py",
        ),
    )
    stairway_suite(with_urls, chain, {**MIXED_SETTINGS, **HANG_SETTINGS}, conftest=SHORT_HANG)

    result = with_urls.runpytest_subprocess(
        "-n", "2", "alembic.ini::one_head", "alembic.ini::stairway"
    )

    result.assert_outcomes(passed=1, failed=1)
    _printed_once(result, r"\b[12]\s*(?:of|/|out of)\s*3\b")
