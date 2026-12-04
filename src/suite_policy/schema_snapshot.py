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

Holdings say how much data the tables hold: rows per table and partition, both with its
descendants and on its own, and non-null values per column other than stored generated ones.
Contents
are each table's row count and the md5 of the sorted md5 digests of its rows' text. Both are read
in the same process under the same session settings, so two reads compare.

Every function opens nothing: it reads through the connection it is given. The caller reads the
schema, the holdings and the contents of one moment inside one read-only ``REPEATABLE READ``
transaction, and closes the connection before Alembic runs again.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import psycopg

    Connection = psycopg.Connection[tuple[object, ...]]

Snapshot = Mapping[str, str]
"""``{"column public.users.nickname": "text NULL", …}``: one entry per object of the schema."""

Contents = Mapping[str, tuple[int, str]]
"""``{"public.users": (3, "<md5>"), …}``: each table's row count and the digest of its rows."""


@dataclass(frozen=True)
class Holdings:
    """Rows per table and non-null values per column, keyed ``schema.table`` and
    ``schema.table.column``; and each one's identity in the catalogue (a table's ``oid``, a
    column's table ``oid`` and ``attnum``), which changes when the object is dropped and created
    again.

    ``rows`` counts a table with its partitions and inheriting tables; ``own`` counts only the
    rows that physically lie in the table itself (none for a partitioned table). Partitions are
    held too, by rows, own rows and identity, not by columns. A stored generated column is not
    held: the database, not the check, puts its values in."""

    rows: Mapping[str, int]
    values: Mapping[str, int]
    identity: Mapping[str, str]
    own: Mapping[str, int] = field(default_factory=dict)


def read_schema(connection: Connection, version_table: str) -> dict[str, str]:
    """The snapshot of the schema the connection's database has now; ``version_table`` is
    ``schema.table``."""
    snapshot: dict[str, str] = {}
    for query in _SCHEMA_QUERIES:
        for key, value in connection.execute(query).fetchall():
            snapshot[str(key)] = str(value)
    found = connection.execute("select to_regclass(%s)::text", (version_table,)).fetchone()
    if found is not None and found[0] is not None:
        rows = connection.execute(f"select version_num::text from {_quoted(version_table)}")
        for (version,) in rows.fetchall():
            snapshot[f"version {version_table} {version}"] = "applied"
    return dict(sorted(snapshot.items()))


def schema_differences(expected: Snapshot, actual: Snapshot) -> list[str]:
    """Every line in which ``actual`` differs from ``expected``: missing, extra or changed."""
    lines: list[str] = []
    for key in sorted(set(expected) | set(actual)):
        if key not in actual:
            lines.append(f"missing {key}: {expected[key]}")
        elif key not in expected:
            lines.append(f"extra {key}: {actual[key]}")
        elif expected[key] != actual[key]:
            lines.append(f"changed {key}: {expected[key]} -> {actual[key]}")
    return lines


def tables_of(snapshot: Snapshot) -> list[str]:
    """The tables a snapshot holds, ``schema.table``."""
    return [key.removeprefix(_TABLE) for key in snapshot if key.startswith(_TABLE)]


def changed_tables(previous: Snapshot, current: Snapshot) -> list[str]:
    """The tables of ``current`` that ``previous`` lacks, or whose definition, columns,
    constraints, indexes or triggers differ from it."""
    tables = tables_of(current)
    changed: set[str] = set()
    for key in set(previous) | set(current):
        if previous.get(key) == current.get(key):
            continue
        kind, _, rest = key.partition(" ")
        if kind == "table":
            changed.add(rest)
        elif kind in _TABLE_PARTS:
            changed.add(rest.rpartition(".")[0])
    return [table for table in tables if table in changed]


def read_holdings(connection: Connection, version_table: str) -> Holdings:
    """What every table of the database except ``version_table`` holds now."""
    rows: dict[str, int] = {}
    own: dict[str, int] = {}
    values: dict[str, int] = {}
    identity: dict[str, str] = {}
    for table, oid, columns in _tables_with_columns(connection, version_table):
        identity[table] = str(oid)
        counted = "".join(f", count({_identifier(name)})" for name, _ in columns)
        found = connection.execute(
            f"select count(*), ({_OWN_ROWS}{_quoted(table)}){counted} from {_quoted(table)}"
        ).fetchone()
        assert found is not None
        rows[table] = int(str(found[0]))
        own[table] = int(str(found[1]))
        for (name, number), count in zip(columns, found[2:], strict=True):
            column = f"{table}.{name}"
            values[column] = int(str(count))
            identity[column] = f"{oid}.{number}"
    for partition, relation in connection.execute(_PARTITIONS).fetchall():
        name = str(partition)
        if name == version_table:
            continue
        found = connection.execute(
            f"select count(*), ({_OWN_ROWS}{_quoted(name)}) from {_quoted(name)}"
        ).fetchone()
        assert found is not None
        rows[name] = int(str(found[0]))
        own[name] = int(str(found[1]))
        identity[name] = str(relation)
    return Holdings(rows=rows, values=values, identity=identity, own=own)


def read_contents(connection: Connection, version_table: str) -> dict[str, tuple[int, str]]:
    """Row count and the md5 of the sorted md5 digests of the rows' text, for every table except
    ``version_table``."""
    contents: dict[str, tuple[int, str]] = {}
    for table, _, _ in _tables_with_columns(connection, version_table):
        found = connection.execute(
            "select count(*), md5(coalesce(string_agg(digest, '' order by digest), '')) "
            f"from (select md5(row_.*::text) as digest from {_quoted(table)} as row_) as digests"
        ).fetchone()
        assert found is not None
        contents[table] = (int(str(found[0])), str(found[1]))
    return contents


def lost_data(
    previous: Snapshot,
    before: Snapshot,
    after: Snapshot,
    held: Holdings,
    seeded: Holdings,
    remaining: Holdings,
    existed: Holdings | None = None,
) -> list[str]:
    """The tables and columns present in ``before`` whose identity in ``held`` is in none of
    ``remaining``'s objects — dropped, or dropped and created again — and that held data. A table
    or column renamed keeps its identity and lost nothing.

    ``previous`` is the schema before the revision's upgrade: an object absent from it is one the
    revision created. ``held`` is what the objects held right before the downgrade; ``seeded`` is
    what they held right after the upgrade, before the check put its rows in. An object the revision
    created counts only what it held beyond ``seeded``; one that existed before counts everything in
    ``held``. ``existed`` is what the database held before the upgrade: given, an object existed
    before when its identity is among ``existed``'s, so a table or column the revision renamed still
    counts everything; without it, when ``previous`` has its name.

    A table counts the rows that physically lie in it (``own``): a partitioned table holds none of
    its own, so dropping one is charged to each of its partitions that is gone, and a partition
    detached and kept loses nothing.
    Lines read ``table public.users (1 rows)`` and ``column public.users.nickname (1 values)``.
    """
    earlier = None if existed is None else set(existed.identity.values())
    lost: list[str] = []
    gone_tables: set[str] = set()
    for table in tables_of(before):
        if not _gone(f"{_TABLE}{table}", table, after, held, remaining):
            continue
        gone_tables.add(table)
        new = _created(table, f"{_TABLE}{table}", previous, held, earlier)
        count = _beyond(table, new, held.own, seeded.own)
        if count:
            lost.append(f"table {table} ({count} rows)")
    for key in before:
        if not key.startswith(_COLUMN):
            continue
        column = key.removeprefix(_COLUMN)
        table = column.rpartition(".")[0]
        if table in gone_tables or not _gone(key, column, after, held, remaining):
            continue
        new = _created(column, key, previous, held, earlier)
        count = _beyond(column, new, held.values, seeded.values)
        if count:
            lost.append(f"column {column} ({count} values)")
    return lost


def _gone(key: str, name: str, after: Snapshot, held: Holdings, remaining: Holdings) -> bool:
    """The object ``held`` knows as ``name`` is no longer in the database under any name: its
    identity is in none of ``remaining``'s objects (a renamed table or column keeps its identity, a
    dropped and created one gets a new one). An object ``held`` has no identity for is gone when
    ``after`` lacks it."""
    was = held.identity.get(name)
    if was is None:
        return key not in after
    return was not in remaining.identity.values()


def _created(
    name: str, key: str, previous: Snapshot, held: Holdings, earlier: set[str] | None
) -> bool:
    """The revision created the object ``held`` knows as ``name``: its identity is not among the
    ``earlier`` ones, or, without them or an identity, ``previous`` lacks its name."""
    was = held.identity.get(name)
    if earlier is None or was is None:
        return key not in previous
    return was not in earlier


def _beyond(name: str, created: bool, held: Mapping[str, int], seeded: Mapping[str, int]) -> int:
    count = held.get(name, 0)
    if not created:
        return count
    return max(0, count - seeded.get(name, 0))


_TABLE = "table "
_COLUMN = "column "
_TABLE_PARTS = ("column", "constraint", "index", "trigger")

# Objects outside the system schemas and not owned by an extension.
_OWN_NAMESPACE = """
    n.nspname not in ('pg_catalog', 'information_schema', 'pg_toast')
    and n.nspname not like 'pg\\_temp\\_%' and n.nspname not like 'pg\\_toast\\_temp\\_%'
"""


def _not_extension_member(catalog: str, oid: str) -> str:
    return (
        "not exists (select 1 from pg_depend d where d.classid = "
        f"'{catalog}'::regclass and d.objid = {oid} and d.deptype = 'e')"
    )


_SCHEMA_QUERIES: tuple[str, ...] = (
    f"""
    select 'schema ' || n.nspname, 'schema'
    from pg_namespace n
    where {_OWN_NAMESPACE} and {_not_extension_member("pg_namespace", "n.oid")}
    """,
    """
    select 'extension ' || e.extname, e.extversion || ' in ' || n.nspname
    from pg_extension e join pg_namespace n on n.oid = e.extnamespace
    """,
    f"""
    select 'table ' || n.nspname || '.' || c.relname,
        case c.relkind when 'p' then 'partitioned by ' || pg_get_partkeydef(c.oid)
            else 'table' end
        || case when c.relispartition then
            ' partition of ' || (select pn.nspname || '.' || pc.relname from pg_inherits i
                join pg_class pc on pc.oid = i.inhparent
                join pg_namespace pn on pn.oid = pc.relnamespace
                where i.inhrelid = c.oid)
            || ' ' || pg_get_expr(c.relpartbound, c.oid)
            else '' end
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where c.relkind in ('r', 'p') and {_OWN_NAMESPACE}
        and {_not_extension_member("pg_class", "c.oid")}
    """,
    f"""
    select 'column ' || n.nspname || '.' || c.relname || '.' || a.attname,
        format_type(a.atttypid, a.atttypmod)
        || case when a.attnotnull then ' NOT NULL' else ' NULL' end
        || case when a.attidentity = 'a' then ' identity always'
            when a.attidentity = 'd' then ' identity by default' else '' end
        || case when a.attgenerated = 's' then ' generated as ' || pg_get_expr(ad.adbin, ad.adrelid)
            when ad.adbin is not null then ' default ' || pg_get_expr(ad.adbin, ad.adrelid)
            else '' end
        || case when a.attcollation <> t.typcollation
            then ' collate ' || (select collname from pg_collation where oid = a.attcollation)
            else '' end
    from pg_attribute a
    join pg_class c on c.oid = a.attrelid
    join pg_namespace n on n.oid = c.relnamespace
    join pg_type t on t.oid = a.atttypid
    left join pg_attrdef ad on ad.adrelid = a.attrelid and ad.adnum = a.attnum
    where c.relkind in ('r', 'p', 'v', 'm', 'f') and a.attnum > 0 and not a.attisdropped
        and {_OWN_NAMESPACE} and {_not_extension_member("pg_class", "c.oid")}
    """,
    f"""
    select 'constraint ' || n.nspname || '.' || c.relname || '.' || k.conname,
        pg_get_constraintdef(k.oid)
        || case when k.condeferrable then ' DEFERRABLE' else '' end
        || case when k.condeferred then ' INITIALLY DEFERRED' else '' end
    from pg_constraint k
    join pg_class c on c.oid = k.conrelid
    join pg_namespace n on n.oid = c.relnamespace
    where {_OWN_NAMESPACE} and {_not_extension_member("pg_class", "c.oid")}
    """,
    f"""
    select 'constraint ' || n.nspname || '.' || t.typname || '.' || k.conname,
        pg_get_constraintdef(k.oid)
    from pg_constraint k
    join pg_type t on t.oid = k.contypid
    join pg_namespace n on n.oid = t.typnamespace
    where k.contypid <> 0 and {_OWN_NAMESPACE} and {_not_extension_member("pg_type", "t.oid")}
    """,
    f"""
    select 'index ' || n.nspname || '.' || c.relname || '.' || i.relname,
        pg_get_indexdef(x.indexrelid)
    from pg_index x
    join pg_class i on i.oid = x.indexrelid
    join pg_class c on c.oid = x.indrelid
    join pg_namespace n on n.oid = c.relnamespace
    where {_OWN_NAMESPACE} and {_not_extension_member("pg_class", "c.oid")}
    """,
    f"""
    select 'type ' || n.nspname || '.' || t.typname,
        case t.typtype
            when 'e' then 'enum (' || (select string_agg(quote_literal(e.enumlabel), ', '
                order by e.enumsortorder) from pg_enum e where e.enumtypid = t.oid) || ')'
            when 'c' then 'composite (' || (select string_agg(quote_ident(a.attname) || ' '
                || format_type(a.atttypid, a.atttypmod), ', ' order by a.attname)
                from pg_attribute a where a.attrelid = t.typrelid and a.attnum > 0
                and not a.attisdropped) || ')'
            when 'd' then 'domain ' || format_type(t.typbasetype, t.typtypmod)
                || case when t.typnotnull then ' NOT NULL' else '' end
                || coalesce(' default ' || t.typdefault, '')
            when 'r' then 'range of ' || (select format_type(r.rngsubtype, null)
                from pg_range r where r.rngtypid = t.oid)
            else 'type ' || t.typtype::text
        end
    from pg_type t
    join pg_namespace n on n.oid = t.typnamespace
    where {_OWN_NAMESPACE} and t.typtype in ('e', 'c', 'd', 'r', 'b', 'p', 'm')
        and (t.typtype <> 'c' or (select c.relkind from pg_class c where c.oid = t.typrelid) = 'c')
        and not (t.typcategory = 'A' and t.typelem <> 0)
        and {_not_extension_member("pg_type", "t.oid")}
    """,
    f"""
    select 'sequence ' || n.nspname || '.' || c.relname,
        format_type(s.seqtypid, null) || ' start ' || s.seqstart || ' increment '
        || s.seqincrement || ' min ' || s.seqmin || ' max ' || s.seqmax || ' cache '
        || s.seqcache || case when s.seqcycle then ' cycle' else '' end
    from pg_sequence s
    join pg_class c on c.oid = s.seqrelid
    join pg_namespace n on n.oid = c.relnamespace
    where {_OWN_NAMESPACE} and {_not_extension_member("pg_class", "c.oid")}
    """,
    f"""
    select case c.relkind when 'm' then 'materialized view ' else 'view ' end
        || n.nspname || '.' || c.relname,
        pg_get_viewdef(c.oid)
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where c.relkind in ('v', 'm') and {_OWN_NAMESPACE}
        and {_not_extension_member("pg_class", "c.oid")}
    """,
    f"""
    select 'function ' || n.nspname || '.' || p.proname
        || '(' || pg_get_function_identity_arguments(p.oid) || ')',
        case when p.prokind = 'a' then 'aggregate returning '
            || format_type(p.prorettype, null) else pg_get_functiondef(p.oid) end
    from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where {_OWN_NAMESPACE} and {_not_extension_member("pg_proc", "p.oid")}
    """,
    f"""
    select 'trigger ' || n.nspname || '.' || c.relname || '.' || g.tgname,
        pg_get_triggerdef(g.oid)
        || case g.tgenabled when 'D' then ' DISABLED' else '' end
    from pg_trigger g
    join pg_class c on c.oid = g.tgrelid
    join pg_namespace n on n.oid = c.relnamespace
    where not g.tgisinternal and {_OWN_NAMESPACE}
        and {_not_extension_member("pg_class", "c.oid")}
    """,
)

_TABLES_WITH_COLUMNS = f"""
    select n.nspname || '.' || c.relname, c.oid::bigint,
        coalesce(
            (select array_agg(a.attname::text order by a.attnum) from pg_attribute a
                where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
                    and a.attgenerated = ''),
            '{{}}'),
        coalesce(
            (select array_agg(a.attnum::integer order by a.attnum) from pg_attribute a
                where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
                    and a.attgenerated = ''),
            '{{}}')
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where c.relkind in ('r', 'p') and not c.relispartition and {_OWN_NAMESPACE}
        and {_not_extension_member("pg_class", "c.oid")}
    order by 1
"""


_OWN_ROWS = "select count(*) from only "

_PARTITIONS = f"""
    select n.nspname || '.' || c.relname, c.oid::bigint
    from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where c.relkind in ('r', 'p') and c.relispartition and {_OWN_NAMESPACE}
        and {_not_extension_member("pg_class", "c.oid")}
    order by 1
"""


def _tables_with_columns(
    connection: Connection, version_table: str
) -> Iterable[tuple[str, int, list[tuple[str, int]]]]:
    """Every table but partitions and the version table, with its ``oid`` and its columns
    (name and ``attnum``) other than stored generated ones."""
    for table, oid, names, numbers in connection.execute(_TABLES_WITH_COLUMNS).fetchall():
        if str(table) == version_table:
            continue
        assert isinstance(names, list)
        assert isinstance(numbers, list)
        yield str(table), int(str(oid)), list(zip(map(str, names), map(int, numbers), strict=True))


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quoted(table: str) -> str:
    """``schema.table`` as a quoted SQL name."""
    schema, _, name = table.partition(".")
    return f"{_identifier(schema)}.{_identifier(name)}"
