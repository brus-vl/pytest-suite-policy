"""The revisions of a product's Alembic chain, as data.

See "The migration check" in the README.

The chain is read through Alembic's own script directory, in the order Alembic applies it: from the
bases towards the heads, every revision after the revisions it comes down from. Reading it imports
the revision modules, which may import product code, so :func:`read_chain` runs only inside the
runner process (``alembic_runner``), never in the test process.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Revision:
    """One revision of the chain.

    ``down`` holds the revisions it comes down from: none for a base, two or more for a merge.
    """

    id: str
    down: tuple[str, ...]
    path: Path


@dataclass(frozen=True)
class Chain:
    """Every revision in the order Alembic applies them, and the heads of the chain."""

    revisions: tuple[Revision, ...]
    heads: tuple[str, ...]


class ChainUnreadable(RuntimeError):
    """Alembic could not read the chain: a missing script location, a revision that breaks."""


def read_chain(config_path: Path, root: Path) -> Chain:
    """The chain the Alembic configuration at ``config_path`` names, with relative paths in it
    resolved from ``root`` as the command line run there would."""
    raise NotImplementedError
