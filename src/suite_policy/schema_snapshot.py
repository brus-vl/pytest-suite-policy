"""What a database's schema is, and what data it holds, read from PostgreSQL's catalogue.

See "The migration check" in the README.

A schema snapshot maps one line per object to its definition as the server prints it. Compared:

- schemas; extensions with their version;
- tables, partitioning included;
- columns with type, nullability, default, identity and generation;
- constraints, indexes, enum and other types, sequences (their definition);
- views, functions, triggers;
- the rows of Alembic's version table.

Not compared: column order, sequence positions, objects owned by extensions, system schemas. Two
snapshots are equal exactly when the schemas are, and their difference is a list of lines a person
can read.

Holdings say how much data the tables hold: rows per table and non-null values per column. Contents
are each table's row count and the md5 of the sorted md5 digests of its rows' text. Both are read
in the same process under the same session settings, so two reads compare.

Every function opens nothing: it reads through the connection it is given. The caller reads the
schema, the holdings and the contents of one moment inside one read-only ``REPEATABLE READ``
transaction, and closes the connection before Alembic runs again.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import psycopg

Snapshot = Mapping[str, str]
"""``{"column public.users.nickname": "text NULL", …}``: one entry per object of the schema."""


@dataclass(frozen=True)
class Holdings:
    """Rows per table and non-null values per column, keyed ``schema.table`` and
    ``schema.table.column``; and each one's identity in the catalogue (a table's ``oid``, a
    column's table ``oid`` and ``attnum``), which changes when the object is dropped and created
    again."""

    rows: Mapping[str, int]
    values: Mapping[str, int]
    identity: Mapping[str, str]


def read_schema(
    connection: psycopg.Connection[tuple[object, ...]], version_table: str
) -> dict[str, str]:
    """The snapshot of the schema the connection's database has now; ``version_table`` is
    ``schema.table``."""
    raise NotImplementedError


def schema_differences(expected: Snapshot, actual: Snapshot) -> list[str]:
    """Every line in which ``actual`` differs from ``expected``: missing, extra or changed."""
    raise NotImplementedError


def tables_of(snapshot: Snapshot) -> list[str]:
    """The tables a snapshot holds, ``schema.table``."""
    raise NotImplementedError


def read_holdings(
    connection: psycopg.Connection[tuple[object, ...]], version_table: str
) -> Holdings:
    """What every table of the database except ``version_table`` holds now."""
    raise NotImplementedError


def read_contents(
    connection: psycopg.Connection[tuple[object, ...]], version_table: str
) -> dict[str, tuple[int, str]]:
    """Row count and the md5 of the sorted md5 digests of the rows' text, for every table except
    ``version_table``."""
    raise NotImplementedError


def lost_data(
    previous: Snapshot,
    before: Snapshot,
    after: Snapshot,
    held: Holdings,
    seeded: Holdings,
    remaining: Holdings,
) -> list[str]:
    """The tables and columns present in ``before`` and gone in ``after``, or present in both with
    another identity in ``remaining`` than in ``held`` (dropped and created again), that held data.

    ``previous`` is the schema before the revision's upgrade: an object absent from it is one the
    revision created. ``held`` is what the objects held right before the downgrade; ``seeded`` is
    what they held right after the upgrade, before the check put its rows in. An object the revision
    created counts only what it held beyond ``seeded``; one that existed before counts everything in
    ``held``.
    Lines read ``table public.users (1 rows)`` and ``column public.users.nickname (1 values)``.
    """
    raise NotImplementedError
