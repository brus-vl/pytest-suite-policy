"""``one_head``: an Alembic chain has exactly one head, and the check reads it without a database.

Reading the chain is the first thing a test of the check does (setup steps 2 and 3), before a
missing test database may skip anything: a chain that cannot be read fails every collected test.
"""

from __future__ import annotations

import pytest
from alembic_projects import (
    ADD_COLOR,
    CREATE_WIDGETS,
    WITHOUT_STAIRWAY,
    Rev,
    assert_counts,
    failures,
    make_suite,
)

pytestmark = pytest.mark.integration

LINEAR = (CREATE_WIDGETS, ADD_COLOR)
TWO_HEADS = (
    Rev("root_rev", file="0001_root.py"),
    Rev("left_head", ("root_rev",), file="0002_left.py"),
    Rev("right_head", ("root_rev",), file="0002_right.py"),
)
BROKEN_REVISION = Rev(
    "broken_rev",
    file="0001_broken.py",
    header='raise RuntimeError("this revision cannot be imported")',
)


def test_a_chain_with_one_head_passes_without_a_database(without_database: pytest.Pytester) -> None:
    make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess("alembic.ini::one_head")

    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK


def test_a_merge_leaves_one_head(without_database: pytest.Pytester) -> None:
    merged = (*TWO_HEADS, Rev("merge_rev", ("left_head", "right_head"), file="0003_merge.py"))
    make_suite(without_database, merged)

    result = without_database.runpytest_subprocess("alembic.ini::one_head")

    result.assert_outcomes(passed=1)


def test_two_heads_fail_naming_both_ids_and_the_configuration_file(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, TWO_HEADS)

    result = without_database.runpytest_subprocess()

    result.assert_outcomes(passed=1, failed=1, skipped=2)
    text = failures(result)
    assert "left_head" in text
    assert "right_head" in text
    assert "alembic.ini" in text
    assert "Traceback" not in text
    assert "suite_policy/" not in text


def test_two_heads_do_not_hide_the_models_comparison(with_urls: pytest.Pytester) -> None:
    """The tests of the check are independent: two heads are still applied and compared."""
    heads = (
        CREATE_WIDGETS,
        Rev("left_head", ("0001",), file="0002_left.py"),
        Rev("right_head", ("0001",), file="0002_right.py"),
    )
    make_suite(with_urls, heads)

    result = with_urls.runpytest_subprocess(*WITHOUT_STAIRWAY)

    result.assert_outcomes(passed=2, failed=1)
    text = failures(result)
    assert "left_head" in text
    assert "right_head" in text


def test_a_chain_with_no_revisions_fails(without_database: pytest.Pytester) -> None:
    make_suite(without_database, ())

    result = without_database.runpytest_subprocess("alembic.ini::one_head")

    result.assert_outcomes(failed=1)
    assert "alembic.ini" in failures(result)


def test_a_chain_that_cannot_be_read_fails_every_collected_test_at_setup(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, (BROKEN_REVISION,))

    result = without_database.runpytest_subprocess()

    assert_counts(result, passed=1, failed=3)
    text = failures(result)
    assert text.count("this revision cannot be imported") >= 3
    assert "setup" in text
    assert "alembic.ini" in text
    assert "suite_policy/" not in text


def test_a_chain_that_cannot_be_read_does_not_fail_a_test_that_is_not_collected(
    without_database: pytest.Pytester,
) -> None:
    make_suite(without_database, (BROKEN_REVISION,), {"suite_migration_compare": "false"})

    result = without_database.runpytest_subprocess()

    assert_counts(result, passed=1, failed=2)
    assert "this revision cannot be imported" in failures(result)


def test_an_unreadable_chain_fails_before_a_missing_database_may_skip(
    without_database: pytest.Pytester,
) -> None:
    """Setup step 3 comes before step 4: ``models_match`` fails here instead of skipping."""
    make_suite(without_database, (BROKEN_REVISION,))

    result = without_database.runpytest_subprocess("alembic.ini::models_match")

    assert_counts(result, failed=1)
    assert "this revision cannot be imported" in failures(result)


def test_a_readable_chain_is_read_before_a_missing_database_skips(
    without_database: pytest.Pytester,
) -> None:
    project = make_suite(without_database, LINEAR)

    result = without_database.runpytest_subprocess("alembic.ini::models_match")

    result.assert_outcomes(skipped=1)
    assert {entry.revision for entry in project.imports()} == {"0001", "0002"}
    assert project.upgrades() == [], "nothing was upgraded: there is no database"
