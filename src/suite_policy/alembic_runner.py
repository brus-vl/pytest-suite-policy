"""Alembic, run in a process of its own against the check's database.

See "The migration check" in the README.

A test of the check starts one runner (``python -m suite_policy.alembic_runner <config path>``) when
it sets up, before its database exists, and keeps it for the whole test. The check's database URL
reaches it in ``SUITE_POLICY_MIGRATION_URL`` (absent when the test has none), and it builds
Alembic's ``Config`` before reading any command. The runner gets:

- the working directory at the rootdir, so relative paths in the configuration resolve as on the
  command line run there;
- the test process's environment as it is then, with every set variable of ``suite_database_env``
  replaced by the check's database URL (spelled as the source variable is), or removed when the test
  has no database; other variables are inherited as they are;
- ``-c lock_timeout=<suite_lock_timeout>`` appended to ``PGOPTIONS``.

The runner builds Alembic's ``Config`` from the file and sets its main option ``sqlalchemy.url`` to
the check's database URL with every ``%`` doubled (the option goes through ``ConfigParser``
interpolation), overriding the file's value.

So the product's ``env.py``, and whatever settings it caches, find the check's database exactly as
they would under ``alembic upgrade``, and nothing the product imports is imported in the test
process. Reading the chain connects to nothing, so it works before the database is created.

Commands, one JSON line each way:

- ``{"command": "chain"}`` — the revisions and the heads (``alembic_chain.read_chain``);
- ``{"command": "apply", "revisions": [...]}`` — one upgrade step per revision, in that order,
  built with ``MigrationStep.upgrade_from_script``;
- ``{"command": "check"}`` — what ``alembic check`` does, on the guarded connection.

``apply`` runs the product's ``env.py`` with a step function of the check's own, which
first asks the migration connection for ``current_database()`` and, if it is not the check's
database, raises inside the migration's transaction, so no step runs there. ``check`` runs
``env.py`` with a function that applies the same guard and then compares the target metadata with
that connection through Alembic's autogenerate API. Every answer is ``{"ok": true, ...}`` or
``{"ok": false, "error": "...", "revision": "<id or empty>"}``: a failed ``apply`` names the
revision whose step failed. A runner that exits or breaks the protocol raises :class:`RunnerGone`.
If the installed Alembic has no ``MigrationStep.upgrade_from_script``, the runner answers every
command with an error naming the installed version and 1.19 as the version tried.

Descriptor 1 is duplicated for these lines and then pointed at descriptor 2, so anything the product
prints goes to standard error. The test process drains standard error on a thread into a bounded
buffer; its last lines are added to an error.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from suite_policy.alembic_chain import Chain
from suite_policy.database import DatabaseUrl


@dataclass(frozen=True)
class Reply:
    """What one command did: ``ok``, or the error that stopped it with the end of the runner's
    standard error, and the revision whose upgrade step failed (empty otherwise)."""

    ok: bool
    error: str = ""
    revision: str = ""


class RunnerGone(RuntimeError):
    """The runner exited or broke the protocol; carries the end of its standard error."""


class AlembicProcess:
    """A running runner bound to the check's database (which need not exist yet), or to none
    (``database=None``: the database variables are removed) for reading the chain alone."""

    def __init__(
        self,
        config_path: Path,
        root: Path,
        database: DatabaseUrl | None,
        variables: tuple[str, ...],
        lock_timeout: str,
    ) -> None:
        raise NotImplementedError

    def chain(self) -> Chain:
        """The chain; raises ``ChainUnreadable`` with Alembic's error."""
        raise NotImplementedError

    def apply(self, revisions: Sequence[str]) -> Reply:
        raise NotImplementedError

    def check(self) -> Reply:
        """``alembic check``: the product's target metadata compared with the database, through
        the comparison options its ``env.py`` gives."""
        raise NotImplementedError

    def close(self) -> None:
        """Close the input, wait up to 2 s, terminate, wait up to 5 s, kill; return once the
        runner has exited."""
        raise NotImplementedError

    def __enter__(self) -> AlembicProcess:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()


def main() -> None:
    """The runner's side: answer commands from standard input until it closes."""
    raise NotImplementedError


if __name__ == "__main__":
    main()
