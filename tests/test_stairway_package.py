"""What the package ships for the stairway: its version, its documentation, what the limits say."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent


def _section(text: str, heading: str) -> str:
    """The text under the heading that contains ``heading``, up to the next heading of its level."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if re.match(r"#+ ", line) and heading in line)
    level = len(lines[start]) - len(lines[start].lstrip("#"))
    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if re.match(r"#+ ", lines[i]) and len(lines[i]) - len(lines[i].lstrip("#")) <= level
        ),
        len(lines),
    )
    return "\n".join(lines[start:end])


def _readme() -> str:
    return (ROOT / "README.md").read_text()


def test_the_package_is_version_0_8_0() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert isinstance(project, dict)
    assert project["version"] == "0.8.0"


def test_the_changelog_tells_what_the_stairway_added() -> None:
    entry = _section((ROOT / "CHANGELOG.md").read_text(), "0.8.0").lower()
    for word in (
        "stairway",
        "suite_migration_forward_only",
        "pytest_suite_migration_rows",
        "destructive_downgrade",
        "_mig1",
    ):
        assert word in entry, word


def test_the_changelog_keeps_the_entry_of_the_first_part() -> None:
    assert "migration check" in _section((ROOT / "CHANGELOG.md").read_text(), "0.7.0").lower()


def test_the_readme_describes_the_stairway_in_the_section_on_the_check() -> None:
    section = _section(_readme(), "The migration check")
    for word in (
        "stairway",
        "suite_migration_forward_only",
        "pytest_suite_migration_rows",
        "DESTRUCTIVE_DOWNGRADE",
        "_mig1",
    ):
        assert word in section, word
    assert "three" in section
    for step in ("rows", "downgrade", "re-upgrade"):
        assert f"`{step}`" in section, step


def test_the_readme_lists_the_forward_only_setting_among_the_settings() -> None:
    settings = _readme().split("## Settings", 1)[1].split("## Fixtures", 1)[0]
    assert "`suite_migration_forward_only`" in settings


def test_the_readme_no_longer_lists_the_stairway_as_something_it_does_not_do() -> None:
    limits = _section(_readme(), "What it does not do yet")
    assert "The stairway of the migration check" not in limits
    assert "every revision upgraded with rows in the tables" not in limits


def test_the_readme_states_what_the_stairway_cannot_decide() -> None:
    """A downgrade that deletes or rewrites rows without dropping a table or column is not held,
    and data moved out of a dropped object counts as the revision's own."""
    limits = _section(_readme(), "What it does not do yet").lower()
    assert "downgrade" in limits
    assert "delete" in limits or "rewrite" in limits
    assert "moved" in limits
