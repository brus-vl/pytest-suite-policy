"""``models_match``: the schema the migrations build is the schema the product's models describe.

Also here, because ``models_match`` is the test that walks the chain: what a failure says, what a
noisy ``env.py`` does to the runner, and the time the walk may take.
"""

from __future__ import annotations

import re

import pytest
from alembic_projects import (
    ADD_COLOR,
    CREATE_WIDGETS,
    EXCLUDE_AUDIT_LOG,
    LOWER_THE_HANG_FLOOR,
    MODELS_WITH_AUDIT_LOG,
    MODELS_WITH_COLOR,
    WITHOUT_STAIRWAY,
    Rev,
    assert_counts,
    check_deviations,
    collected,
    env_source,
    failures,
    make_suite,
    report_lines,
    says_not_compared,
)
from postgres_server import databases

pytestmark = pytest.mark.integration

LINEAR = (CREATE_WIDGETS, ADD_COLOR)


def _sleeper(revision: str, down: str, seconds: float) -> Rev:
    return Rev(
        revision,
        (down,),
        upgrade=f"import time\ntime.sleep({seconds})",
        file=f"{revision}_sleeps.py",
    )


# --- 28: the comparison ------------------------------------------------------------------------


def test_models_that_match_the_migrations_pass(with_urls: pytest.Pytester) -> None:
    make_suite(with_urls, LINEAR, models=MODELS_WITH_COLOR)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.OK


def test_a_model_column_no_migration_adds_fails_the_comparison_with_alembics_list(
    with_urls: pytest.Pytester,
) -> None:
    make_suite(with_urls, (CREATE_WIDGETS,), models=MODELS_WITH_COLOR)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    text = failures(result)
    assert "comparison" in text
    assert "add_column" in text
    assert "color" in text
    assert "alembic.ini" in text, "a failure of no revision shows the configuration file"
    assert "0001" in text, "and names the heads"
    assert "Traceback" not in text
    assert "suite_policy/" not in text


@pytest.mark.parametrize("excluded", [True, False], ids=["excluded", "not excluded"])
def test_objects_env_excludes_through_include_object_are_not_compared(
    with_urls: pytest.Pytester, excluded: bool
) -> None:
    """The models have a table no migration creates; ``env.py`` may say it is not the product's."""
    env = env_source(include_object=EXCLUDE_AUDIT_LOG if excluded else "")
    make_suite(with_urls, (CREATE_WIDGETS,), env=env, models=MODELS_WITH_AUDIT_LOG)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    if excluded:
        result.assert_outcomes(passed=3)
    else:
        result.assert_outcomes(passed=2, failed=1)
        assert "audit_log" in failures(result)


# --- 29: the comparison can be left out, and has to be able to run -----------------------------


def test_leaving_the_comparison_out_removes_the_test_and_prints_a_deviation(
    with_urls: pytest.Pytester,
) -> None:
    make_suite(
        with_urls,
        (CREATE_WIDGETS,),
        {"suite_migration_compare": "false"},
        models=MODELS_WITH_COLOR,  # would not match: nothing compares it
    )

    listing = with_urls.runpytest_subprocess("--collect-only", "-q")
    ids = collected(listing)
    assert "alembic.ini::one_head" in ids
    assert "alembic.ini::models_match" not in ids

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.OK
    deviations = [line for line in check_deviations(result) if says_not_compared(line)]
    assert len(deviations) == 1, report_lines(result)


def test_an_env_without_target_metadata_fails_saying_what_to_do(
    with_urls: pytest.Pytester,
) -> None:
    make_suite(with_urls, (CREATE_WIDGETS,), env=env_source(models=False), models=None)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    text = failures(result)
    assert "target_metadata" in text
    assert "suite_migration_compare" in text


# --- 30: a noisy env.py ------------------------------------------------------------------------

NOISE = """
import sys

for _index in range(1500):
    print("stdout noise", _index, "x" * 100)
    sys.stderr.write("stderr noise %d %s\\n" % (_index, "y" * 100))
os.write(1, b"raw descriptor noise\\n" * 4000)
os.write(1, b'{"ok": true')
"""


def test_an_env_and_revisions_that_print_and_log_a_lot_neither_break_nor_stall_the_check(
    with_urls: pytest.Pytester,
) -> None:
    noisy = tuple(
        Rev(rev.id, rev.down, rev.upgrade, rev.downgrade, rev.file, header=NOISE) for rev in LINEAR
    )
    make_suite(with_urls, noisy, env=env_source(prelude=NOISE), models=MODELS_WITH_COLOR)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.OK


def test_what_a_revision_printed_before_it_failed_is_in_the_failure(
    with_urls: pytest.Pytester,
) -> None:
    refuses = Rev(
        "refusing",
        ("0001",),
        upgrade=(
            "print('the diagnostic of the revision', flush=True)\nraise RuntimeError('refused')"
        ),
        file="0002_refuses.py",
    )
    make_suite(with_urls, (CREATE_WIDGETS, refuses))

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    text = failures(result)
    assert "refused" in text
    assert "the diagnostic of the revision" in text


# --- 31: what a failure says -------------------------------------------------------------------


def test_a_failed_upgrade_names_the_step_the_revision_its_file_and_the_databases_error(
    with_urls: pytest.Pytester,
) -> None:
    explodes = Rev(
        "b7e1c4",
        ("0001",),
        upgrade="op.execute('select 1/0')",
        file="0002_explode.py",
    )
    make_suite(with_urls, (CREATE_WIDGETS, explodes))

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    text = failures(result)
    assert re.search(r"\bupgrade\b", text)
    assert "b7e1c4" in text, "the revision's id"
    assert "0002_explode.py" in text, "its file"
    assert "division by zero" in text, "the database's error"
    assert "suite_policy/" not in text
    assert "migration_check" not in text
    assert "alembic_runner" not in text


def test_a_failure_of_no_revision_shows_the_configuration_file_of_a_subfolder(
    with_urls: pytest.Pytester,
) -> None:
    make_suite(
        with_urls,
        (CREATE_WIDGETS,),
        {"suite_alembic_config": "db/alembic.ini", "testpaths": None},
        config="db/alembic.ini",
        models=MODELS_WITH_COLOR,
    )

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    assert "db/alembic.ini" in failures(result)


# --- 32: the budget and the stale bound --------------------------------------------------------


def test_the_budget_is_the_migration_budget_times_the_number_of_revisions(
    with_urls: pytest.Pytester,
) -> None:
    """Three seconds of sleeping is over the kind's budget of two, and inside four times it."""
    chain = (
        CREATE_WIDGETS,
        _sleeper("slow_one", "0001", 1.0),
        _sleeper("slow_two", "slow_one", 1.0),
        _sleeper("slow_three", "slow_two", 1.0),
    )
    make_suite(with_urls, chain, {"suite_budgets": "migration=2"})

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.OK, report_lines(result)


@pytest.mark.parametrize(("factor", "budget"), [("1", "1.00"), ("2", "2.00")])
def test_the_budget_set_at_setup_follows_the_budget_factor(
    with_urls: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, factor: str, budget: str
) -> None:
    """Two revisions and a budget of half a second: one second, times the factor."""
    monkeypatch.setenv("SUITE_BUDGET_FACTOR", factor)
    make_suite(
        with_urls,
        (CREATE_WIDGETS, _sleeper("slow_one", "0001", 3.0)),
        {"suite_budgets": "migration=0.5"},
    )

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    lines = report_lines(result)
    assert any("tests over their kind budget" in line for line in lines), lines
    overrun = [line for line in lines if re.match(r"\s+alembic.ini::models_match: ", line)]
    assert len(overrun) == 1, lines
    assert f"budget {budget}s" in overrun[0]


STALE_SETTINGS = {
    "suite_hang_factor": "1",
    "suite_budgets": "migration=1",
}
QUICK_PHASES = LOWER_THE_HANG_FLOOR.format(floor=10.0, backstop=30.0)


def test_a_walk_that_could_outlive_the_stale_bound_fails_at_setup_naming_the_setting(
    with_urls: pytest.Pytester, server: None
) -> None:
    """Ten seconds each for the call and the teardown cannot fit in eighteen with the start."""
    before = databases()
    make_suite(
        with_urls,
        LINEAR,
        {**STALE_SETTINGS, "suite_database_stale_hours": "0.005"},
        models=MODELS_WITH_COLOR,
        conftest=QUICK_PHASES,
    )

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    assert_counts(result, passed=2, failed=1)
    text = failures(result)
    assert "suite_database_stale_hours" in text
    assert "setup" in text
    assert not [name for name in databases() - before if name.endswith("_mig2")]


def test_a_walk_inside_the_stale_bound_runs(with_urls: pytest.Pytester) -> None:
    make_suite(
        with_urls,
        LINEAR,
        {**STALE_SETTINGS, "suite_database_stale_hours": "0.05"},
        models=MODELS_WITH_COLOR,
        conftest=QUICK_PHASES,
    )

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=3)
