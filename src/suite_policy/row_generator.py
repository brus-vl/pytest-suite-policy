"""Rows put into a migrated schema, so every revision upgrades and downgrades with data present.

See "The migration check" in the README.

For each table to fill, the product's ``pytest_suite_migration_rows`` hook is asked first; where it
answers ``None``, one row is generated from the table's columns. A generated row gives every column
a value of its type — nullable columns too, so that a dropped column is seen to have held data —
except identity columns, generated columns and columns whose default draws from a sequence, which
the database fills so that the sequence advances. A foreign key takes the key of a row already in
the referenced table, so tables are filled in the order their keys point; a nullable key pointing at
its own table is left NULL. A partitioned table is filled through its parent. Values come from one
counter, so they do not repeat in one walk while the type has room for them (a boolean or an enum
does not; a time, a narrow number, a short string, a bit string, a network address and a smallint
wrap round); ``serial`` comes from the same counter and never repeats.

A row the hook gives overrides the generated values of the columns it names; the columns it leaves
out are generated as usual. An empty list from the hook leaves the table as it is.

A table that holds rows when its turn comes, or that the walk's own cleanup emptied and no fill
has given a row since (:attr:`RowGenerator.emptied`), whose generated row the database refuses on
the table's own unique, primary-key, check or exclusion constraint or unique index, is left as it
was and recorded in :attr:`RowGenerator.left`. So is a table with generated rows whose keys that
may not be null need a new row in a table that takes none, when that table counts as holding rows
in the same way, or when the table at the end of the chain takes none only because the walk's own
cleanup emptied it. Any other table neither the generator nor the hook can fill raises
:class:`CannotFill` with the table and the database's error.

One fill runs in one transaction under ``SET CONSTRAINTS ALL DEFERRED``, so a cycle of deferrable
keys closes, and so does the removal of one fill's rows. Each table's rows go in inside a savepoint
of their own, and the table's own deferrable unique, primary-key and exclusion constraints are
checked before it is released, so a refusal rolls back that table alone. Any other error at an
insert, a delete or the commit rolls the whole transaction back and names the table the error's
diagnostics name. The
caller opens the connection and closes it before Alembic runs again.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from suite_policy.hang import TestHung
from suite_policy.schema_snapshot import changed_tables, tables_of

if TYPE_CHECKING:
    import psycopg

    from suite_policy.schema_snapshot import Snapshot

    Connection = psycopg.Connection[tuple[object, ...]]

RowsFor = Callable[[str, str, int], Sequence[Mapping[str, object]] | None]
"""The product's hook: ``(revision, table, serial)`` → rows, or ``None`` for "generate"."""

HOOK = "pytest_suite_migration_rows"


class CannotFill(RuntimeError):
    """A table neither the generator nor the hook could put a row into."""

    def __init__(self, table: str, reason: str) -> None:
        super().__init__(f"{table}: {reason}")
        self.table = table
        self.reason = reason


class RowsMoved(RuntimeError):
    """A row one fill put into a table without a key was no longer where the fill left it."""


@dataclass(frozen=True)
class Left:
    """A table one fill left as it was, and why."""

    revision: str
    table: str
    """``schema.table``."""
    cause: str
    """``"refused"``: the database refused the check's row; ``"key"``: a not-null key, directly
    or along a chain of such keys, needs a new row in a table that does not take one;
    ``"hook"``: the hook answered an empty list."""
    detail: str
    """The constraint or unique index the database reported (``refused``), the table at the end
    of the key chain that takes no new row (``key``), or empty (``hook``)."""
    emptied_at: str | None = None
    """The revision whose cleanup emptied the table, when it held no rows and counted as holding
    them only because the walk had emptied it; ``None`` otherwise, and always for ``hook``."""
    target_emptied_at: str | None = None
    """For ``key``: the revision whose cleanup emptied the table at the end of the chain, when
    that table counted as holding rows only because the walk had emptied it; ``None``
    otherwise."""


class _NoNewRow(Exception):
    """A table filled for another table's key takes no new row (S9)."""

    def __init__(
        self, table: str, why: str, holds_rows: bool, emptied_at: str | None = None
    ) -> None:
        super().__init__(table)
        self.table = table
        """The table at the end of the key chain that takes no new row."""
        self.why = why
        """What happened there, as the failure text says it."""
        self.holds_rows = holds_rows
        """Whether that table held rows another table's key could point at."""
        self.emptied_at = emptied_at
        """The revision whose cleanup emptied that table, when only that made it take no row."""
        self.generated = False
        """Whether the chosen table that needed it was generating its rows."""


@dataclass(frozen=True)
class _Holding:
    """Whether a table counts as holding rows when its savepoint opens, and on what basis."""

    counts: bool
    emptied_at: str | None
    """The revision whose cleanup emptied the table, when only that makes it count."""

    @classmethod
    def read(cls, connection: Connection, table: str, emptied: Mapping[int, str]) -> _Holding:
        if not _empty(connection, table):
            return cls(True, None)
        at = emptied.get(_oid(connection, table))
        return cls(at is not None, at)


class RowsKept(RuntimeError):
    """A delete of a row one fill put in removed nothing, yet the row is still there."""


@dataclass(frozen=True)
class Inserted:
    """The rows one fill put into one table.

    Each row is found again by the table's primary key, or its replica identity index, as the
    insert returned it, so the product's own triggers may rewrite it in between. A table with
    neither finds its rows by the relation holding each one and its physical address (``ctid``) —
    a row put in through a partitioned parent lives in a partition — which holds only until
    anything writes to the row.
    """

    table: str
    rows: tuple[tuple[str, str], ...]
    """``(relation, ctid)`` pairs, ``relation`` as ``schema.table``."""
    key: tuple[tuple[str, str], ...] = ()
    """The key's columns as ``(name, type)``; empty for a table without a key."""
    key_values: tuple[tuple[str, ...], ...] = ()
    """Each row's key values as text, in the order of ``rows``."""
    partitioned: bool = False
    """The table is partitioned, so a key finds its rows in whichever partition holds them."""


@dataclass(frozen=True)
class _Column:
    name: str
    sql_type: str
    """The column's type as SQL spells it (``format_type``), the cast every value goes through."""
    not_null: bool
    left_to_database: bool
    """An identity or generated column, or one whose default draws from a sequence."""
    kind: _ValueType
    element: _ValueType | None
    """The element type of an array column."""


@dataclass(frozen=True)
class _ValueType:
    """What a generated value is made from: the type itself, or a domain's base type."""

    name: str
    category: str
    typtype: str
    modifier: int
    first_label: str | None


@dataclass(frozen=True)
class _ForeignKey:
    columns: tuple[str, ...]
    target: str
    target_columns: tuple[str, ...]
    one_to_one: bool


@dataclass(frozen=True)
class _Table:
    name: str
    columns: tuple[_Column, ...]
    keys: tuple[_ForeignKey, ...]
    key: tuple[tuple[str, str], ...]
    """The primary key's (or replica identity index's) columns as ``(name, type)``; may be empty."""
    partitioned: bool

    def column(self, name: str) -> _Column | None:
        return next((column for column in self.columns if column.name == name), None)


class RowGenerator:
    """Puts rows into tables for one walk, keeping the counter its values come from."""

    def __init__(self, rows_for: RowsFor, version_table: str) -> None:
        self._rows_for = rows_for
        self.left: list[Left] = []
        """Every table a completed fill left as it was, at most once per table per fill."""
        self.emptied: dict[int, str] = {}
        """The oid of each table the walk's own cleanup emptied (with every table under it and the
        partition root of an emptied partition), with the revision whose cleanup first emptied it;
        a refused row there leaves the table as it is. A fill that puts a row into the table takes
        it out again."""
        self._version_table = version_table
        self._counter = itertools.count(1)
        self._declined: set[str] = set()
        """The tables the hook answered an empty list for in the current fill."""

    def tables_to_fill(
        self,
        connection: Connection,
        previous: Snapshot,
        current: Snapshot,
        renewed: Collection[str] = (),
    ) -> list[str]:
        """The tables created or changed between ``previous`` and ``current``, the ``renewed``
        ones (created again under a name ``previous`` already had) and every empty table, never
        the version table or a partition, in the order their foreign keys point."""
        roots = _roots(connection)
        changed = {
            roots.get(table, table) for table in [*changed_tables(previous, current), *renewed]
        }
        chosen = [
            table
            for table in tables_of(current)
            if table != self._version_table
            and roots.get(table) == table
            and (table in changed or _empty(connection, table))
        ]
        return _in_key_order(chosen, _references(connection, chosen))

    def fill(
        self,
        connection: Connection,
        revision: str,
        tables: Sequence[str],
    ) -> list[Inserted]:
        """Put rows into ``tables``, in that order; raise :class:`CannotFill`. A table that takes
        no more rows is left as it was and recorded in :attr:`left` once the fill completes."""
        import psycopg

        inserted: list[Inserted] = []
        left: list[Left] = []
        writing = [tables[0] if tables else ""]
        self._declined = set()
        try:
            with connection.transaction():
                connection.execute("set constraints all deferred")
                for table in tables:
                    writing[0] = table
                    self._fill_chosen(connection, revision, table, writing, inserted, left)
        except psycopg.Error as error:
            named = _table_named(error) or writing[0]
            raise CannotFill(named, _error_text(error)) from error
        self.left.extend(left)
        return inserted

    def _fill_chosen(
        self,
        connection: Connection,
        revision: str,
        table: str,
        writing: list[str],
        inserted: list[Inserted],
        left: list[Left],
    ) -> None:
        """Fill one chosen table at its own turn, or leave it as it was (S2, S6, S9)."""
        holding = _Holding.read(connection, table, self.emptied)
        try:
            outcome = self._fill_table(connection, revision, table, (), writing, inserted, holding)
        except _NoNewRow as missing:
            if not (missing.generated and (holding.counts or missing.emptied_at is not None)):
                advice = (
                    f"give rows for {table} from the hook {HOOK} that point at rows "
                    f"{missing.table} already holds, or answer [] for {table}"
                    if missing.holds_rows
                    else f"{missing.table} holds no rows to point at, so answer [] for {table} "
                    f"from the hook {HOOK}"
                )
                raise CannotFill(
                    table,
                    f"its keys need a new row in {missing.table}, which takes no new row: "
                    f"{missing.why}; {advice}",
                ) from None
            left.append(
                Left(
                    revision,
                    table,
                    "key",
                    missing.table,
                    holding.emptied_at,
                    missing.emptied_at,
                )
            )
            return
        if outcome == "hook":
            left.append(Left(revision, table, "hook", ""))
        elif outcome:
            left.append(Left(revision, table, "refused", outcome, holding.emptied_at))

    def _ask(self, revision: str, table: str) -> tuple[list[Mapping[str, object]], bool]:
        """The hook's rows for ``table`` and whether they are generated (the hook answered
        ``None``); an empty list means "leave the table". An empty list holds for the rest of the
        fill: a table needed again for another table's key is not asked again. Any other answer
        is asked for afresh, with a new serial, each time the table is needed."""
        if table in self._declined:
            return [], False
        rows, generated = self._ask_hook(revision, table)
        if not rows:
            self._declined.add(table)
        return rows, generated

    def _ask_hook(self, revision: str, table: str) -> tuple[list[Mapping[str, object]], bool]:
        serial = next(self._counter)
        try:
            answer = self._rows_for(revision, table, serial)
        except TestHung:
            raise
        except Exception as error:
            raise CannotFill(
                table, f"the hook {HOOK} raised {type(error).__name__}: {error}"
            ) from error
        if answer is None:
            return [{}], True
        try:
            rows = list(answer)
        except TestHung:
            raise
        except Exception as error:
            raise CannotFill(
                table,
                f"the hook {HOOK} gave {answer!r}, which is not a list of rows: "
                f"{type(error).__name__}: {error}",
            ) from error
        if not all(isinstance(row, Mapping) for row in rows):
            raise CannotFill(table, f"the hook {HOOK} gave rows that are not mappings: {rows!r}")
        return rows, False

    def _fill_table(
        self,
        connection: Connection,
        revision: str,
        table: str,
        making: tuple[str, ...],
        writing: list[str],
        inserted: list[Inserted],
        holding: _Holding | None = None,
    ) -> str:
        """Put the rows of one table in, inside a savepoint of its own: the hook's, or one
        generated row, and record them in ``inserted``, after any row put into a referenced table
        first. ``making`` holds the tables waiting for this one to give them a row to point at;
        it is empty for a chosen table at its own turn.

        A chosen table that takes no more rows is rolled back to its savepoint and the reason
        returned: ``"hook"`` for an empty list, or the constraint the database refused its row on;
        an empty string when it was filled. A table filled for another table's key that takes no
        new row raises :class:`_NoNewRow` instead."""
        import psycopg

        rows, generated = self._ask(revision, table)
        if not rows:
            if making:
                raise _NoNewRow(
                    table, f"the hook {HOOK} gave no rows for it", not _empty(connection, table)
                )
            return "hook"
        if holding is None:
            holding = _Holding.read(connection, table, self.emptied)
        shape = _shape(connection, table)
        mark = len(inserted)
        try:
            with connection.transaction():
                self._insert_rows(connection, revision, shape, rows, making, writing, inserted)
                own = _own_deferrable_keys(connection, table)
                if own:
                    connection.execute(f"set constraints {', '.join(own)} immediate")
                    connection.execute(f"set constraints {', '.join(own)} deferred")
        except _NoNewRow as missing:
            del inserted[mark:]
            if not making:
                missing.generated = generated
            raise
        except psycopg.Error as error:
            del inserted[mark:]
            refused = _refused_on(connection, table, error)
            if not (generated and holding.counts and refused):
                raise
            if making:
                raise _NoNewRow(
                    table,
                    f"the database refused the check's row there on {refused}",
                    not _empty(connection, table),
                    holding.emptied_at,
                ) from None
            return refused
        except BaseException:
            del inserted[mark:]
            raise
        self.emptied.pop(_oid(connection, table), None)
        return ""

    def _insert_rows(
        self,
        connection: Connection,
        revision: str,
        shape: _Table,
        rows: Sequence[Mapping[str, object]],
        making: tuple[str, ...],
        writing: list[str],
        inserted: list[Inserted],
    ) -> None:
        table = shape.name
        recorded: list[tuple[int, str, tuple[str, ...]]] = []
        for given in rows:
            unknown = sorted(set(given) - {column.name for column in shape.columns})
            if unknown:
                raise CannotFill(
                    table,
                    f"the hook {HOOK} gave values for {', '.join(unknown)}, which the table "
                    "does not have",
                )
            values: dict[str, object] = {name: value for name, value in given.items()}
            for key in shape.keys:
                if any(column in given for column in key.columns):
                    continue
                values.update(
                    self._key_values(
                        connection, revision, shape, key, (*making, table), writing, inserted
                    )
                )
            for column in shape.columns:
                if column.name in values or column.left_to_database:
                    continue
                values[column.name] = self._value(column)
            writing[0] = table
            recorded.append(_insert(connection, shape, values))
        names = _relation_names(connection, {oid for oid, _, _ in recorded})
        inserted.append(
            Inserted(
                table=table,
                rows=tuple((names[oid], ctid) for oid, ctid, _ in recorded),
                key=shape.key,
                key_values=tuple(values for _, _, values in recorded) if shape.key else (),
                partitioned=shape.partitioned,
            )
        )

    def _key_values(
        self,
        connection: Connection,
        revision: str,
        shape: _Table,
        key: _ForeignKey,
        making: tuple[str, ...],
        writing: list[str],
        inserted: list[Inserted],
    ) -> dict[str, object]:
        """Values for a foreign key's columns: a row of the referenced table (one no row points at
        yet, for a one-to-one key), a new one put in first when there is none, or NULL."""
        nullable = all(
            not column.not_null for column in shape.columns if column.name in key.columns
        )
        nothing: dict[str, object] = {column: None for column in key.columns}
        if key.target == shape.name:
            if nullable:
                return nothing
            raise CannotFill(
                shape.name,
                f"its key ({', '.join(key.columns)}) must point at a row of {shape.name} itself "
                "and may not be null; make the key deferrable and give the row through the hook "
                f"{HOOK}, which can make it point at itself",
            )
        found = _referenced_row(connection, shape.name, key)
        if found is None and not nullable:
            if key.target in making:
                cycle = (*making[making.index(key.target) :], key.target)
                raise CannotFill(
                    shape.name,
                    "the tables form a cycle of keys that may not be null: "
                    f"{' -> '.join(cycle)}; make those keys deferrable and give rows that close "
                    f"the cycle through the hook {HOOK}",
                )
            self._fill_table(connection, revision, key.target, making, writing, inserted)
            found = _referenced_row(connection, shape.name, key)
        if found is None:
            return nothing
        return dict(zip(key.columns, found, strict=True))

    def _value(self, column: _Column) -> str:
        if column.element is not None:
            element = _generated(column.element, next(self._counter))
            return "{" + json.dumps(element) + "}"
        return _generated(column.kind, next(self._counter))


def delete_inserted(connection: Connection, inserted: Sequence[Inserted]) -> int:
    """Remove exactly the rows one fill put in, in one transaction with constraints deferred, and
    return how many of them were already gone.

    A row is found by its key. A keyed row no longer found was removed by the product's own trigger
    or key and is counted as gone; one a trigger or rule kept from being deleted raises
    ``RowsKept``. A row of a table without a key is found by its ``ctid``; when it
    is no longer there, a row the product deleted cannot be told from one it rewrote, so
    ``RowsMoved`` is raised rather than removing anything on a guess.
    """
    gone = 0
    with connection.transaction():
        connection.execute("set constraints all deferred")
        for entry in reversed(inserted):
            if entry.key:
                scope = "" if entry.partitioned else "only "
                matched = " and ".join(
                    f"{_identifier(name)} = cast(%s as {sql_type})" for name, sql_type in entry.key
                )
                for values in reversed(entry.key_values):
                    deleted = connection.execute(
                        f"delete from {scope}{_quoted(entry.table)} where {matched}", values
                    ).rowcount
                    kept = connection.execute(
                        f"select 1 from {scope}{_quoted(entry.table)} where {matched}", values
                    ).fetchone()
                    if kept is not None:
                        raise RowsKept(
                            f"{entry.table}: a row the fill put in is still there after its "
                            "delete: a trigger or rule on the table kept it"
                        )
                    if not deleted:
                        gone += 1
                continue
            for relation, ctid in reversed(entry.rows):
                deleted = connection.execute(
                    f"delete from only {_quoted(relation)} where ctid = %s::tid", (ctid,)
                ).rowcount
                if deleted != 1:
                    raise RowsMoved(
                        f"{entry.table}: a row the fill put in is no longer where it was "
                        f"({relation} at {ctid}); the table has no primary key, so the check "
                        "cannot tell a row the product deleted from one it rewrote, and removes "
                        "no row on a guess. Give the table a primary key"
                    )
    return gone


def empty_tables(connection: Connection, tables: Sequence[str]) -> list[str]:
    """Remove every row of ``tables`` and of the tables whose foreign keys point at them; return
    every table emptied."""
    pointing = _pointing_at(connection)
    children = _inheriting(connection)
    emptied: list[str] = []
    waiting = list(tables)
    while waiting:
        table = waiting.pop(0)
        if table in emptied:
            continue
        emptied.append(table)
        for reached in _with_children(table, children):
            waiting.extend(sorted(pointing.get(reached, ())))
    if emptied:
        with connection.transaction():
            connection.execute(f"truncate {', '.join(_quoted(table) for table in emptied)} cascade")
    return emptied


def _inheriting(connection: Connection) -> dict[str, list[str]]:
    """Each table with tables inheriting from it (not partitions), mapped to those tables."""
    rows = connection.execute(_INHERITING).fetchall()
    found: dict[str, list[str]] = {}
    for parent, child in rows:
        found.setdefault(str(parent), []).append(str(child))
    return found


def _with_children(table: str, children: Mapping[str, list[str]]) -> list[str]:
    """``table`` and every table inheriting from it, at any level, which emptying it empties."""
    reached = [table]
    for current in reached:
        reached.extend(child for child in children.get(current, ()) if child not in reached)
    return reached


_INHERITING = """
    select pn.nspname || '.' || p.relname, cn.nspname || '.' || c.relname
    from pg_inherits i
    join pg_class p on p.oid = i.inhparent
    join pg_namespace pn on pn.oid = p.relnamespace
    join pg_class c on c.oid = i.inhrelid
    join pg_namespace cn on cn.oid = c.relnamespace
    where not c.relispartition
    order by 1, 2
"""


def emptied_oids(connection: Connection, tables: Sequence[str]) -> list[int]:
    """The oids of every relation emptying ``tables`` with ``TRUNCATE … CASCADE`` emptied: each of
    them, every table under them (partitions at every level and inheriting children), and the
    partition root of each partition among them."""
    if not tables:
        return []
    rows = connection.execute(_EMPTIED, ([_quoted(table) for table in tables],)).fetchall()
    return [int(str(row[0])) for row in rows]


_EMPTIED = """
    with recursive under(oid) as (
        select unnest(%s::regclass[])::oid
        union
        select i.inhrelid from pg_inherits i join under u on i.inhparent = u.oid
    )
    select oid::bigint from under
    union
    select pg_partition_root(oid)::bigint from under where pg_partition_root(oid) is not null
"""


# --- reading the catalogue ------------------------------------------------------------------------

_ROOTS = """
    select n.nspname || '.' || c.relname, rn.nspname || '.' || r.relname
    from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    join pg_class r on r.oid = coalesce(pg_partition_root(c.oid), c.oid)
    join pg_namespace rn on rn.oid = r.relnamespace
    where c.relkind in ('r', 'p')
"""

_KEYS = """
    select n.nspname || '.' || c.relname, rn.nspname || '.' || r.relname,
        array(select a.attname::text from unnest(k.conkey) with ordinality as key_(number, place)
            join pg_attribute a on a.attrelid = k.conrelid and a.attnum = key_.number
            order by key_.place),
        array(select a.attname::text from unnest(k.confkey) with ordinality as key_(number, place)
            join pg_attribute a on a.attrelid = k.confrelid and a.attnum = key_.number
            order by key_.place),
        exists (select 1 from pg_index x where x.indrelid = k.conrelid and x.indisunique
            and x.indpred is null and x.indexprs is null
            and (select array_agg(v order by v) from unnest(x.indkey::smallint[]) v)
                = (select array_agg(v order by v) from unnest(k.conkey) v))
    from pg_constraint k
    join pg_class c on c.oid = k.conrelid
    join pg_namespace n on n.oid = c.relnamespace
    join pg_class r on r.oid = k.confrelid
    join pg_namespace rn on rn.oid = r.relnamespace
    where k.contype = 'f' and k.conparentid = 0 and k.conrelid = %s::regclass
    order by k.conname
"""

_ROW_KEY = """
    select a.attname, format_type(a.atttypid, a.atttypmod)
    from (select x.indrelid, x.indkey, x.indnkeyatts from pg_index x
        where x.indrelid = %s::regclass and (x.indisprimary or x.indisreplident)
        order by x.indisprimary desc limit 1) as i
    cross join lateral unnest(i.indkey::smallint[]) with ordinality as key_(number, place)
    join pg_attribute a on a.attrelid = i.indrelid and a.attnum = key_.number
    where key_.place <= i.indnkeyatts
    order by key_.place
"""

_POINTING = """
    select rn.nspname || '.' || r.relname, cn.nspname || '.' || c.relname
    from pg_constraint k
    join pg_class r on r.oid = coalesce(pg_partition_root(k.confrelid), k.confrelid)
    join pg_namespace rn on rn.oid = r.relnamespace
    join pg_class c on c.oid = coalesce(pg_partition_root(k.conrelid), k.conrelid)
    join pg_namespace cn on cn.oid = c.relnamespace
    where k.contype = 'f'
"""

_COLUMNS = """
    select a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
        a.attidentity <> '' or a.attgenerated <> ''
            or coalesce(pg_get_expr(ad.adbin, ad.adrelid), '') like '%%nextval(%%',
        v.typname, v.typcategory, v.typtype::text, vmod,
        (select e.enumlabel from pg_enum e where e.enumtypid = v.oid
            order by e.enumsortorder limit 1),
        el.typname, el.typcategory, el.typtype::text,
        (select e.enumlabel from pg_enum e where e.enumtypid = el.oid
            order by e.enumsortorder limit 1)
    from pg_attribute a
    join pg_type t on t.oid = a.atttypid
    cross join lateral (select case when t.typtype = 'd' then t.typbasetype else t.oid end as vtype,
        case when t.typtype = 'd' then t.typtypmod else a.atttypmod end as vmod) as resolved
    join pg_type v on v.oid = resolved.vtype
    left join pg_type el on v.typcategory = 'A' and el.oid = v.typelem and v.typelem <> 0
    left join pg_attrdef ad on ad.adrelid = a.attrelid and ad.adnum = a.attnum
    where a.attrelid = %s::regclass and a.attnum > 0 and not a.attisdropped
    order by a.attnum
"""


def _roots(connection: Connection) -> dict[str, str]:
    """Every table, mapped to itself or, for a partition, to the partitioned table at its root."""
    return {str(table): str(root) for table, root in connection.execute(_ROOTS).fetchall()}


def _references(connection: Connection, tables: Sequence[str]) -> dict[str, list[tuple[str, bool]]]:
    """For each of ``tables``, the other tables of the list its keys point at, and whether the key
    may be null."""
    chosen = set(tables)
    found: dict[str, list[tuple[str, bool]]] = {table: [] for table in tables}
    for table in tables:
        shape = _shape(connection, table)
        for key in shape.keys:
            if key.target == table or key.target not in chosen:
                continue
            nullable = all(
                not column.not_null for column in shape.columns if column.name in key.columns
            )
            found[table].append((key.target, nullable))
    return found


def _in_key_order(
    tables: Sequence[str], references: Mapping[str, list[tuple[str, bool]]]
) -> list[str]:
    """``tables`` with every table after the tables its keys point at. In a cycle, a table whose
    remaining keys may all be null goes first; otherwise the first in the given order."""
    placed: list[str] = []
    waiting = list(tables)
    while waiting:

        def unmet(table: str) -> list[tuple[str, bool]]:
            return [
                (target, nullable) for target, nullable in references[table] if target not in placed
            ]

        ready = next((table for table in waiting if not unmet(table)), None)
        if ready is None:
            ready = next(
                (table for table in waiting if all(nullable for _, nullable in unmet(table))),
                waiting[0],
            )
        waiting.remove(ready)
        placed.append(ready)
    return placed


def _shape(connection: Connection, table: str) -> _Table:
    columns = tuple(
        _Column(
            name=str(row[0]),
            sql_type=str(row[1]),
            not_null=bool(row[2]),
            left_to_database=bool(row[3]),
            kind=_ValueType(
                name=str(row[4]),
                category=str(row[5]),
                typtype=str(row[6]),
                modifier=int(str(row[7])),
                first_label=None if row[8] is None else str(row[8]),
            ),
            element=(
                None
                if row[9] is None
                else _ValueType(
                    name=str(row[9]),
                    category=str(row[10]),
                    typtype=str(row[11]),
                    modifier=-1,
                    first_label=None if row[12] is None else str(row[12]),
                )
            ),
        )
        for row in connection.execute(_COLUMNS, (_quoted(table),)).fetchall()
    )
    keys = tuple(
        _ForeignKey(
            columns=tuple(map(str, _listed(row[2]))),
            target=str(row[1]),
            target_columns=tuple(map(str, _listed(row[3]))),
            one_to_one=bool(row[4]),
        )
        for row in connection.execute(_KEYS, (_quoted(table),)).fetchall()
    )
    key = tuple(
        (str(name), str(sql_type))
        for name, sql_type in connection.execute(_ROW_KEY, (_quoted(table),)).fetchall()
    )
    partitioned = connection.execute(
        "select relkind = 'p' from pg_class where oid = %s::regclass", (_quoted(table),)
    ).fetchone()
    return _Table(
        name=table,
        columns=columns,
        keys=keys,
        key=key,
        partitioned=bool(partitioned and partitioned[0]),
    )


def _pointing_at(connection: Connection) -> dict[str, set[str]]:
    pointing: dict[str, set[str]] = {}
    for target, source in connection.execute(_POINTING).fetchall():
        if str(target) != str(source):
            pointing.setdefault(str(target), set()).add(str(source))
    return pointing


def _empty(connection: Connection, table: str) -> bool:
    found = connection.execute(f"select not exists (select 1 from {_quoted(table)})").fetchone()
    return bool(found and found[0])


def _referenced_row(
    connection: Connection, table: str, key: _ForeignKey
) -> tuple[object, ...] | None:
    columns = ", ".join(f"r.{_identifier(name)}" for name in key.target_columns)
    query = f"select {columns} from {_quoted(key.target)} as r"
    if key.one_to_one:
        matched = " and ".join(
            f"t.{_identifier(mine)} = r.{_identifier(theirs)}"
            for mine, theirs in zip(key.columns, key.target_columns, strict=True)
        )
        query += f" where not exists (select 1 from {_quoted(table)} as t where {matched})"
    return connection.execute(query + " limit 1").fetchone()


def _own_deferrable_keys(connection: Connection, table: str) -> list[str]:
    """The schema-qualified, quoted names of the deferrable unique, primary-key and exclusion
    constraints of ``table`` and of all its partitions, at every level."""
    rows = connection.execute(_OWN_DEFERRABLE_KEYS, (_quoted(table), _quoted(table))).fetchall()
    return [str(row[0]) for row in rows]


_TREE = """
    select relid from pg_partition_tree(%s::regclass)
    union select %s::regclass
"""

_OWN_DEFERRABLE_KEYS = f"""
    select distinct '"' || replace(n.nspname, '"', '""') || '"."'
        || replace(k.conname, '"', '""') || '"'
    from pg_constraint k
    join pg_class c on c.oid = k.conrelid
    join pg_namespace n on n.oid = c.relnamespace
    where k.condeferrable and k.contype in ('u', 'p', 'x') and k.conrelid in ({_TREE})
    order by 1
"""

_OWN_REFUSAL = f"""
    select exists (
        select 1 from pg_constraint k
        where k.conname = %s and k.contype in ('u', 'p', 'c', 'x') and k.conrelid in ({_TREE})
            and k.conrelid = %s::regclass
    ) or exists (
        select 1 from pg_index x join pg_class i on i.oid = x.indexrelid
        where x.indisunique and i.relname = %s and x.indrelid in ({_TREE})
            and x.indrelid = %s::regclass
    )
"""

_REFUSALS = ("23505", "23514", "23P01")


def _refused_on(connection: Connection, table: str, error: psycopg.Error) -> str:
    """The name of the constraint or unique index of ``table`` (or of one of its partitions) the
    database refused a row on, as the error reports it; empty for any other error."""
    constraint = error.diag.constraint_name
    if error.sqlstate not in _REFUSALS or not constraint:
        return ""
    relation = _table_named(error)
    if not relation:
        return ""
    where = _quoted(relation)
    tree = (_quoted(table), _quoted(table))
    found = connection.execute(
        _OWN_REFUSAL, (constraint, *tree, where, constraint, *tree, where)
    ).fetchone()
    return constraint if found and found[0] else ""


def _oid(connection: Connection, table: str) -> int:
    found = connection.execute("select %s::regclass::oid::bigint", (_quoted(table),)).fetchone()
    assert found is not None
    return int(str(found[0]))


def _relation_names(connection: Connection, oids: set[int]) -> dict[int, str]:
    if not oids:
        return {}
    rows = connection.execute(
        "select c.oid::bigint, n.nspname || '.' || c.relname from pg_class c "
        "join pg_namespace n on n.oid = c.relnamespace where c.oid = any(%s::oid[])",
        (sorted(oids),),
    ).fetchall()
    return {int(str(oid)): str(name) for oid, name in rows}


def _insert(
    connection: Connection, shape: _Table, values: Mapping[str, object]
) -> tuple[int, str, tuple[str, ...]]:
    from psycopg.types.json import Jsonb

    names = [name for name in values if shape.column(name) is not None]
    if names:
        casts = []
        parameters: list[object] = []
        for name in names:
            column = shape.column(name)
            assert column is not None
            value = values[name]
            if isinstance(value, Mapping):
                value = Jsonb(dict(value))
            casts.append(f"cast(%s as {column.sql_type})")
            parameters.append(value)
        statement = (
            f"insert into {_quoted(shape.name)} "
            f"({', '.join(_identifier(name) for name in names)}) values ({', '.join(casts)})"
        )
    else:
        statement = f"insert into {_quoted(shape.name)} default values"
        parameters = []
    returned = "".join(f", {_identifier(name)}::text" for name, _ in shape.key)
    found = connection.execute(
        f"{statement} returning tableoid::bigint, ctid::text{returned}", parameters
    ).fetchone()
    if found is None:
        raise CannotFill(
            shape.name,
            "the insert returned no row: a trigger or rule on the table kept the row out or put "
            "it elsewhere, so the check could not find it again to remove it",
        )
    return int(str(found[0])), str(found[1]), tuple(str(value) for value in found[2:])


# --- values ---------------------------------------------------------------------------------------

_EPOCH = datetime(2000, 1, 1)
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _base36(number: int) -> str:
    text = ""
    while True:
        number, digit = divmod(number, 36)
        text = _DIGITS[digit] + text
        if not number:
            return text


def _generated(kind: _ValueType, number: int) -> str:
    """The text of a value of ``kind`` made from ``number``, which the walk never gives twice."""
    if kind.typtype == "e" and kind.first_label is not None:
        return kind.first_label
    name = kind.name
    if name == "bool":
        return "false"
    if name == "int2":
        return str(10_000 + number % 22_768)
    if name in ("int4", "int8", "oid"):
        return str(1_000_000 + number)
    if name == "numeric":
        return _numeric(kind.modifier, number)
    if name in ("float4", "float8"):
        return f"{1_000_000 + number}.5"
    if name == "money":
        return str(number)
    if name == "uuid":
        return f"00000000-0000-4000-8000-{number:012x}"
    if name == "date":
        return (_EPOCH + timedelta(days=number)).date().isoformat()
    if name == "timestamp":
        return (_EPOCH + timedelta(seconds=number)).isoformat(sep=" ")
    if name == "timestamptz":
        return (_EPOCH + timedelta(seconds=number)).isoformat(sep=" ") + "+00:00"
    if name == "time":
        return (_EPOCH + timedelta(seconds=number % 86_400)).time().isoformat()
    if name == "timetz":
        return (_EPOCH + timedelta(seconds=number % 86_400)).time().isoformat() + "+00:00"
    if name == "interval":
        return f"{number} seconds"
    if name in ("json", "jsonb"):
        return json.dumps({"value": number})
    if name == "bytea":
        return f"\\x{number:08x}"
    if name in ("inet", "cidr"):
        address = f"10.{(number >> 16) & 255}.{(number >> 8) & 255}.{number & 255}"
        return address + "/32" if name == "cidr" else address
    if name == "macaddr":
        return f"08:00:2b:{(number >> 16) & 255:02x}:{(number >> 8) & 255:02x}:{number & 255:02x}"
    if name in ("bit", "varbit"):
        bits = format(number, "b")
        if name == "bit" and kind.modifier > 0:
            bits = bits.zfill(kind.modifier)[-kind.modifier :]
        return bits
    if name == "xml":
        return f"<value>{number}</value>"
    if kind.category == "S":
        return _text(kind, number)
    if kind.category == "N":
        return str(number)
    return f"v{number}"


def _text(kind: _ValueType, number: int) -> str:
    """``v<number>``, or as many base-36 digits of it as a bounded length holds."""
    text = f"v{number}"
    limit = kind.modifier - 4 if kind.name in ("varchar", "bpchar") and kind.modifier > 4 else 0
    if limit and len(text) > limit:
        return _base36(number)[-limit:]
    return text


def _numeric(modifier: int, number: int) -> str:
    if modifier < 4:
        return str(1_000_000 + number)
    precision = ((modifier - 4) >> 16) & 0xFFFF
    scale = (modifier - 4) & 0xFFFF
    room = precision - scale
    if room <= 0:
        return "0"
    if 10**room > 1_000_000 + number:
        return str(1_000_000 + number)
    return str(number % 10**room)


# --- names and errors -----------------------------------------------------------------------------


def _listed(value: object) -> list[object]:
    assert isinstance(value, list)
    return value


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quoted(table: str) -> str:
    schema, _, name = table.partition(".")
    return f"{_identifier(schema)}.{_identifier(name)}"


def _table_named(error: psycopg.Error) -> str:
    """The table the database's diagnostics name, as ``schema.table``; empty when they name
    none."""
    diagnostics = error.diag
    if not diagnostics.table_name:
        return ""
    return f"{diagnostics.schema_name or 'public'}.{diagnostics.table_name}"


def _error_text(error: psycopg.Error) -> str:
    text = str(error).strip()
    detail = error.diag.message_detail
    if detail and detail not in text:
        text += f" ({detail})"
    return text
