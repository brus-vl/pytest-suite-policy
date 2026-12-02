"""The kind of a test and what that kind may touch, decided at collection.

See "Kinds of tests" in the README.

A pure decision over what pytest already knows about a test — its markers, the fixtures it reaches
(directly or through other fixtures) and the directories it sits in — so the rules can be read and
tested without running pytest.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from suite_policy.settings import Settings


@dataclass(frozen=True)
class Classification:
    """What collection decided about one test.

    ``kind`` is empty when the test does not carry exactly one kind; ``problems`` are the reasons
    the test fails before it runs, phrased to follow "this test".
    """

    kind: str
    limit: float
    problems: tuple[str, ...]


def kind_directory(directories: Collection[str], settings: Settings) -> str:
    """The outermost directory named after a kind: ``tests/database/orders/`` gives ``database``.

    The outermost, because the layout is ``tests/<kind>/<module>/``; a module directory that happens
    to share a kind's name (``tests/integration/database/``) does not change the kind.
    """
    for directory in directories:
        if directory in settings.kinds:
            return directory
    return ""


def classify(
    markers: Collection[str],
    fixtures: Collection[str],
    directories: Collection[str],
    slow: Mapping[str, object] | None,
    settings: Settings,
) -> Classification:
    problems: list[str] = []
    marked = [kind for kind in settings.kinds if kind in markers]
    kind = marked[0] if len(marked) == 1 else ""
    if not kind and settings.kind_check:
        found = ", ".join(marked) if marked else "none"
        problems.append(
            f"needs exactly one kind marker of {', '.join(settings.kinds)}; found {found}"
        )

    if settings.kind_directories:
        directory = kind_directory(directories, settings)
        if directory and kind and directory != kind:
            problems.append(
                f"is marked {kind} but sits under {directory}/; a directory named after a kind "
                f"holds only tests of that kind"
            )

    problems.extend(_reach_problems(kind, set(fixtures), settings))

    limit = settings.budgets.get(kind, 0.0)
    if slow is not None:
        max_seconds = slow.get("max_seconds")
        reason = slow.get("reason")
        if not isinstance(max_seconds, int | float) or not isinstance(reason, str) or not reason:
            problems.append("marks itself slow without max_seconds=<number> and reason=<text>")
        else:
            limit = float(max_seconds)

    return Classification(kind=kind, limit=limit * settings.budget_factor, problems=tuple(problems))


def _reach_problems(kind: str, fixtures: set[str], settings: Settings) -> list[str]:
    if kind in settings.pure_kinds:
        reached = sorted(fixtures & (settings.database_fixtures | settings.app_fixtures))
        advice = "replace the fixture with a fake, or move the test to the kind that owns it"
    elif kind in settings.no_database_kinds:
        reached = sorted(fixtures & settings.database_fixtures)
        advice = "a boundary is checked with fakes behind it; persistence belongs to `database`"
    elif kind in settings.rollback_kinds:
        reached = sorted(fixtures & settings.commit_fixtures)
        advice = "real commits are for `integration`; here the rolled-back session is the database"
    else:
        return []
    if not reached:
        return []
    return [f"is a {kind} test but reaches {', '.join(reached)}; {advice}"]
