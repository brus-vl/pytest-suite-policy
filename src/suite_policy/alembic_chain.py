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
