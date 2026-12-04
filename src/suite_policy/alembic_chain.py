"""The revisions of a product's Alembic chain, as data.

See "The migration check" in the README.

The chain is read through Alembic's own script directory, in the order Alembic applies it: from the
bases towards the heads, every revision after the revisions it comes down from. Reading it imports
the revision modules, which may import product code, so :func:`read_chain` runs only inside the
runner process (``alembic_runner``), never in the test process.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from alembic.config import Config
    from alembic.script import ScriptDirectory


@dataclass(frozen=True)
class Revision:
    """One revision of the chain.

    ``down`` holds the revisions it comes down from: none for a base, two or more for a merge.
    ``depends`` holds the revisions of the same chain it names in ``depends_on``.
    ``deliberate`` is the reason the revision gives for a downgrade that drops data, or ``None``.
    ``has_downgrade`` says whether the module defines a module-level ``downgrade`` function.
    """

    id: str
    down: tuple[str, ...]
    path: Path
    depends: tuple[str, ...] = ()
    deliberate: str | None = None
    has_downgrade: bool = True


@dataclass(frozen=True)
class Chain:
    """Every revision in the order Alembic applies them, and the heads of the chain."""

    revisions: tuple[Revision, ...]
    heads: tuple[str, ...]


class ChainUnreadable(RuntimeError):
    """Alembic could not read the chain: a missing script location, a revision that breaks."""


DELIBERATE_MARK = "DESTRUCTIVE_DOWNGRADE"
"""A revision declares that its downgrade drops data on purpose with a module-level string constant
of this name, read from the file's source with ``ast`` rather than taken from the imported module::

    DESTRUCTIVE_DOWNGRADE = "the import log is rebuilt from the bank's statements"
"""


def deliberate_reason(source: str) -> str | None:
    """The reason a revision's source gives in ``DESTRUCTIVE_DOWNGRADE``: a module-level plain or
    annotated assignment of a non-empty string literal. ``None`` otherwise; one inside a function, a
    class or a conditional block does not count. Two module-level assignments raise
    ``ChainUnreadable``."""
    raise NotImplementedError


def alembic_config(config_path: Path, root: Path) -> Config:
    """Alembic's configuration from ``config_path``, its relative ``script_location`` resolved from
    ``root``, as the command line run there would."""
    from alembic.config import Config

    config = Config(str(config_path))
    location = config.get_main_option("script_location")
    if location and ":" not in location and not Path(location).is_absolute():
        config.set_main_option("script_location", str(root / location))
    return config


def script_directory(config: Config) -> ScriptDirectory:
    """The script directory ``config`` names, every revision imported; raises
    :class:`ChainUnreadable` with Alembic's error."""
    from alembic.script import ScriptDirectory

    try:
        script = ScriptDirectory.from_config(config)
        script.revision_map.get_revisions("heads")
    except Exception as error:
        raise ChainUnreadable(_described(error)) from error
    return script


def chain_of(script: ScriptDirectory) -> Chain:
    """The chain ``script`` holds, bases first."""
    try:
        walked = list(reversed(list(script.walk_revisions("base", "heads"))))
        heads = tuple(script.get_heads())
    except Exception as error:
        raise ChainUnreadable(_described(error)) from error
    revisions = {
        found.revision: Revision(
            id=found.revision, down=_ids(found.down_revision), path=Path(found.path)
        )
        for found in walked
    }
    return Chain(revisions=_ordered(revisions), heads=heads)


def read_chain(config_path: Path, root: Path) -> Chain:
    """The chain the Alembic configuration at ``config_path`` names, with relative paths in it
    resolved from ``root`` as the command line run there would."""
    try:
        config = alembic_config(config_path, root)
    except Exception as error:
        raise ChainUnreadable(_described(error)) from error
    return chain_of(script_directory(config))


def _described(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def _ids(value: str | Sequence[str] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _ordered(revisions: dict[str, Revision]) -> tuple[Revision, ...]:
    """Every revision after the revisions it comes down from, otherwise in Alembic's walk order."""
    placed: set[str] = set()
    ordered: list[Revision] = []
    waiting = list(revisions)
    while waiting:
        ready = next(
            (
                candidate
                for candidate in waiting
                if all(
                    down in placed or down not in revisions for down in revisions[candidate].down
                )
            ),
            waiting[0],
        )
        waiting.remove(ready)
        placed.add(ready)
        ordered.append(revisions[ready])
    return tuple(ordered)
