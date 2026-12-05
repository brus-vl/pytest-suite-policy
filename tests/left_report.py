"""The report lines about tables the stairway left as they were, written out from the plan.

A table the check leaves as it is (the database refused its row, its keys need a row in a table that
takes none, or the product's hook gave no rows) is named in one deviation line per ``(cause, table,
detail, state, target state)``. These builders spell the three lines out in full, so a test
compares a whole line and never a fragment of one.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from alembic_projects import deviation_lines

AS_IT_WAS = "as it was"
ADVICE = (
    "if it can take no more rows, answer [] for it from the hook pytest_suite_migration_rows, "
    "otherwise give a row it accepts"
)


EMPTIED_ASK = (
    "it holds no rows only because of the check's own cleanup: a row it accepts next to the rows "
    "it held, from the hook pytest_suite_migration_rows, keeps the tables keyed to it checked, "
    "and a table that admits a single row has no such row"
)


def emptied_state(revision: str) -> str:
    """How a table reads when it held no rows and counted as holding them only because the walk's
    own cleanup had emptied it at ``revision``."""
    return f"empty, as the check's own cleanup left it at revision {revision}"


def at(revisions: Sequence[str]) -> str:
    """``revision 0001`` or ``revisions 0001, 0002``."""
    return ("revision " if len(revisions) == 1 else "revisions ") + ", ".join(revisions)


def refused_line(
    table: str, revisions: Sequence[str], constraint: str, state: str = AS_IT_WAS
) -> str:
    """The refused sentence; its ending depends on the state: the usual advice when the table held
    rows, the note about the walk's cleanup when it holds none only because the walk emptied it."""
    ask = ADVICE if state == AS_IT_WAS else EMPTIED_ASK
    return (
        f"DEVIATION: stairway: {table} was left {state} at {at(revisions)}, since the database "
        f"refused the check's row on {constraint}; {ask}"
    )


def key_line(
    table: str,
    revisions: Sequence[str],
    target: str,
    state: str = AS_IT_WAS,
    target_emptied_at: str | None = None,
) -> str:
    """The key sentence; ``target_emptied_at`` adds the suffix naming the revision whose cleanup
    emptied the table at the end of the chain, and the clause that says the table is no longer
    checked for lost data."""
    suffix = (
        ""
        if target_emptied_at is None
        else (
            f", as the check's own cleanup emptied it at revision {target_emptied_at},"
            f" so {table} is not checked for lost data at those revisions"
        )
    )
    return (
        f"DEVIATION: stairway: {table} was left {state} at {at(revisions)}, since its keys need "
        f"a new row in {target}, which {target} does not take{suffix}"
    )


def hook_line(table: str, revisions: Sequence[str]) -> str:
    return (
        f"DEVIATION: stairway: the hook pytest_suite_migration_rows gave no rows for {table} at "
        f"{at(revisions)}, so it was left as it was"
    )


def left_lines(result: pytest.RunResult) -> list[str]:
    """The deviation lines about left tables, in the order the report prints them."""
    return [
        line
        for line in deviation_lines(result)
        if " was left " in line or " gave no rows for " in line
    ]


def stairway_lines(result: pytest.RunResult) -> list[str]:
    """Every deviation line the stairway itself printed, in order (not the run's configuration
    lines)."""
    return [line for line in deviation_lines(result) if line.startswith("DEVIATION: stairway: ")]
