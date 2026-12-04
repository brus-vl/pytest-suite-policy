"""Rows put into a migrated schema, so every revision upgrades and downgrades with data present.

See "The migration check" in the README.

For each table to fill, the product's ``pytest_suite_migration_rows`` hook is asked first; where it
answers ``None``, one row is generated from the table's columns. A generated row gives every column
a value of its type — nullable columns too, so that a dropped column is seen to have held data —
except identity columns, generated columns and columns whose default draws from a sequence, which
the database fills so that the sequence advances. A foreign key takes the key of a row already in
the referenced table, so tables are filled in the order their keys point; a nullable key pointing at
its own table is left NULL. A partitioned table is filled through its parent. Values come from one
counter, so they never repeat in one walk; ``serial`` comes from the same counter.

A row the hook gives overrides the generated values of the columns it names; the columns it leaves
out are generated as usual. A table neither the generator nor the hook can fill is never skipped: it
raises :class:`CannotFill` with the table and the database's error.

One fill runs in one transaction under ``SET CONSTRAINTS ALL DEFERRED``, so a cycle of deferrable
keys closes, and so does the removal of one fill's rows. An error at an insert, a delete or the
commit rolls the whole transaction back and names the table the error's diagnostics name. The
caller opens the connection and closes it before Alembic runs again.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import psycopg

    from suite_policy.schema_snapshot import Snapshot

RowsFor = Callable[[str, str, int], Sequence[Mapping[str, object]] | None]
"""The product's hook: ``(revision, table, serial)`` → rows, or ``None`` for "generate"."""


class CannotFill(RuntimeError):
    """A table neither the generator nor the hook could put a row into."""

    def __init__(self, table: str, reason: str) -> None:
        super().__init__(f"{table}: {reason}")
        self.table = table
        self.reason = reason


class RowsMoved(RuntimeError):
    """Rows one fill put in were no longer where the fill left them."""


@dataclass(frozen=True)
class Inserted:
    """The rows one fill put into one table, each by the relation holding it and its physical
    address (``ctid``): a row put in through a partitioned parent lives in a partition.

    Valid only until anything else writes to the table: the walk uses it for the downgrade attempt
    right after the fill, when nothing has run in between but a downgrade proven to have changed
    nothing.
    """

    table: str
    rows: tuple[tuple[str, str], ...]
    """``(relation, ctid)`` pairs, ``relation`` as ``schema.table``."""


class RowGenerator:
    """Puts rows into tables for one walk, keeping the counter its values come from."""

    def __init__(self, rows_for: RowsFor, version_table: str) -> None:
        raise NotImplementedError

    def tables_to_fill(
        self,
        connection: psycopg.Connection[tuple[object, ...]],
        previous: Snapshot,
        current: Snapshot,
    ) -> list[str]:
        """The tables created or changed between ``previous`` and ``current`` and every empty
        table, never the version table or a partition, in the order their foreign keys point."""
        raise NotImplementedError

    def fill(
        self,
        connection: psycopg.Connection[tuple[object, ...]],
        revision: str,
        tables: Sequence[str],
    ) -> list[Inserted]:
        """Put rows into ``tables``, in that order; raise :class:`CannotFill`."""
        raise NotImplementedError


def delete_inserted(
    connection: psycopg.Connection[tuple[object, ...]], inserted: Sequence[Inserted]
) -> None:
    """Remove exactly the rows one fill put in, in one transaction with constraints deferred;
    raise ``RowsMoved`` when a table had fewer of them than the fill recorded."""
    raise NotImplementedError


def empty_tables(
    connection: psycopg.Connection[tuple[object, ...]], tables: Sequence[str]
) -> list[str]:
    """Remove every row of ``tables`` and of the tables whose foreign keys point at them; return
    every table emptied."""
    raise NotImplementedError
