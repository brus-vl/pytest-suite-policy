"""What the package ships for the migration check: its plugin entry, extra and documentation."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ("suite_migration_check", "suite_alembic_config", "suite_migration_compare")


def _pyproject() -> dict[str, object]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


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


def test_the_check_is_a_pytest_plugin_of_the_package() -> None:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    entries = project["entry-points"]["pytest11"]
    assert entries["suite_policy_migration_check"] == "suite_policy.migration_check"


def test_the_extra_brings_what_the_check_imports() -> None:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    extra = " ".join(project["optional-dependencies"]["alembic"])
    for needle in ("psycopg", "sqlalchemy>=2.0", "alembic>=1.19"):
        assert needle in extra


def test_the_package_is_developed_against_alembic() -> None:
    groups = _pyproject()["dependency-groups"]
    assert isinstance(groups, dict)
    assert any(item.startswith("alembic") for item in groups["dev"])


def test_the_readme_has_a_section_for_the_check_and_names_its_settings() -> None:
    readme = (ROOT / "README.md").read_text()
    section = _section(readme, "The migration check")
    for name in (*SETTINGS, "one_head", "models_match"):
        assert name in section
    for name in SETTINGS:
        assert f"`{name}`" in readme.split("## Settings", 1)[1].split("## Fixtures", 1)[0]


def test_the_readme_no_longer_lists_the_stairway_among_the_things_it_does_not_do_yet() -> None:
    readme = (ROOT / "README.md").read_text()
    limits = _section(readme, "What it does not do yet")
    assert "The stairway of the migration check" not in limits
    assert "A generic migration check (every revision" not in limits


def test_the_changelog_tells_what_the_check_added() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text()
    entry = _section(changelog, "0.7.0")
    assert "migration check" in entry.lower()
