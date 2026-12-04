"""The revisions of a product's Alembic chain, as data.

See "The migration check" in the README.

The chain is read through Alembic's own script directory, in the order Alembic applies it: from the
bases towards the heads, every revision after the revisions it comes down from. Reading it imports
the revision modules, which may import product code, so :func:`read_chain` runs only inside the
runner process (``alembic_runner``), never in the test process.
"""

from __future__ import annotations

import ast
import tokenize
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

    DESTRUCTIVE_DOWNGRADE = "the audit trail before this revision is archived elsewhere"
"""


def deliberate_reason(source: str) -> str | None:
    """The reason a revision's source gives in ``DESTRUCTIVE_DOWNGRADE``: a module-level plain or
    annotated assignment of a non-empty string literal. ``None`` otherwise; one inside a function, a
    class or a conditional block does not count. Two module-level assignments raise
    ``ChainUnreadable``."""
    found: list[ast.expr | None] = []
    for statement in ast.parse(source).body:
        if isinstance(statement, ast.Assign):
            targets = statement.targets
        elif isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        else:
            continue
        if any(isinstance(target, ast.Name) and target.id == DELIBERATE_MARK for target in targets):
            found.append(statement.value)
    if len(found) > 1:
        raise ChainUnreadable(
            f"{DELIBERATE_MARK} is assigned {len(found)} times at module level; declare it once"
        )
    if not found:
        return None
    (value,) = found
    if isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value:
        return value.value
    return None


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
    revisions: dict[str, Revision] = {}
    for found in walked:
        path = Path(found.path)
        try:
            deliberate = _declared(path, found.module)
            depends = tuple(_resolved(script, name) for name in _ids(found.dependencies))
        except Exception as error:
            why = str(error) if isinstance(error, ChainUnreadable) else _described(error)
            raise ChainUnreadable(f"{path}: {why}") from error
        revisions[found.revision] = Revision(
            id=found.revision,
            down=_ids(found.down_revision),
            path=path,
            depends=depends,
            deliberate=deliberate,
            has_downgrade=callable(getattr(found.module, "downgrade", None)),
        )
    return Chain(revisions=_ordered(revisions), heads=heads)


def _declared(path: Path, module: object) -> str | None:
    """The revision's ``DESTRUCTIVE_DOWNGRADE`` reason, read from its source in the encoding the
    source declares; for a revision shipped without source, the module's own value."""
    if path.suffix != ".py":
        value = getattr(module, DELIBERATE_MARK, None)
        return value if isinstance(value, str) and value else None
    with tokenize.open(path) as source:
        return deliberate_reason(source.read())


def _resolved(script: ScriptDirectory, name: str) -> str:
    """The revision id a ``depends_on`` entry names (an id, a partial id or a branch label)."""
    found = script.get_revision(name)
    if found is None:
        raise ValueError(f"depends_on names {name}, which is not a revision of the chain")
    return found.revision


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
    """Every revision after the revisions it comes down from and depends on, otherwise in
    Alembic's walk order."""
    placed: set[str] = set()
    ordered: list[Revision] = []
    waiting = list(revisions)
    while waiting:
        ready = next(
            (
                candidate
                for candidate in waiting
                if all(
                    earlier in placed or earlier not in revisions
                    for earlier in (*revisions[candidate].down, *revisions[candidate].depends)
                )
            ),
            waiting[0],
        )
        waiting.remove(ready)
        placed.add(ready)
        ordered.append(revisions[ready])
    return tuple(ordered)
