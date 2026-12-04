"""The generic migration check: the product's Alembic chain, run the way production runs it.

See "The migration check" in the README.

With ``suite_migration_check = alembic`` the Alembic configuration file (``suite_alembic_config``,
``alembic.ini`` by default) is collected as a test file holding tests of the ``migration`` kind:

- ``one_head``: the chain has exactly one head;
- ``models_match``: with every revision applied in a fresh database, Alembic's comparison of the
  product's target metadata with the database finds nothing (what ``alembic check`` does).

A run without arguments (from ``testpaths``, or from the rootdir when there are none) collects the
file next to the suite's own tests — each process decides it for itself, xdist workers included;
``pytest alembic.ini`` runs the check alone, and a run that names other paths does not collect it.
The chain is read in the runner process when a test starts, so nothing of the product is imported
here; the budget of ``models_match`` is the ``migration`` budget times the number of revisions. It
works in a fresh database of its own, created next to the source database and dropped afterwards,
never in the process's copy of the migrated template.

A failure names the step — ``setup``, ``upgrade`` or ``comparison`` — with the error Alembic or the
database gave, and the revision and its file for a failed upgrade, or the configuration file for a
failure of no revision; it is rendered without a traceback of the package.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

STEPS = ("setup", "upgrade", "comparison")


class MigrationFailure(Exception):
    """One step of the check failed; rendered by the items' ``repr_failure`` without a traceback.

    ``revision`` and ``path`` are empty for a failure that belongs to no revision (``setup`` before
    the chain is read, ``one_head``, ``comparison``); an ``upgrade`` failure names the revision
    whose step failed.
    """

    def __init__(
        self, step: str, detail: str, revision: str = "", path: Path | None = None
    ) -> None:
        super().__init__(f"{revision} {step}: {detail}".strip())
        self.step = step
        self.detail = detail
        self.revision = revision
        self.path = path


class MigrationChainFile(pytest.File):
    """The Alembic configuration file, collected as the check's tests."""

    def collect(self) -> Iterator[pytest.Item]:
        raise NotImplementedError


class OneHead(pytest.Item):
    def runtest(self) -> None:
        raise NotImplementedError


class ModelsMatch(pytest.Item):
    def runtest(self) -> None:
        raise NotImplementedError


def pytest_configure(config: pytest.Config) -> None:
    """Refuse a check that cannot run; add the configuration file to a run without arguments."""
    raise NotImplementedError


def pytest_collect_file(file_path: Path, parent: pytest.Collector) -> MigrationChainFile | None:
    raise NotImplementedError


def summary_lines(config: pytest.Config) -> Iterator[str]:
    """The check's lines of the report, each a deviation decided by the configuration: the check
    is off, ``models_match`` is not collected, or ``migration`` is not a required kind."""
    raise NotImplementedError
