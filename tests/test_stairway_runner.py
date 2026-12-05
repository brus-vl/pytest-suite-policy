"""What the stairway adds to the chain as data and to the runner.

That is ``undo``, the version table named in replies, and the fields a revision now carries.

``undo r`` runs one Alembic downgrade step built from ``r``'s script and leaves every other applied
revision as it was: a merge un-merges into its parents, a revision on one branch leaves the other
branch applied, the first revision of a second base leaves the first base applied, and a revision
leaves what it names in ``depends_on`` applied. Every reply names Alembic's version table.
"""

from __future__ import annotations

import py_compile
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic_projects import (
    CREATES_THE_FIRST_SCHEMA,
    CUSTOM_VERSION_ENV,
    SEARCH_PATH_ENV,
    Project,
    Rev,
    build_project,
    column_rev,
    env_source,
    sql,
    table_rev,
)
from postgres_server import BASE, execute

from suite_policy.alembic_chain import (
    DELIBERATE_MARK,
    Revision,
    read_chain,
)
from suite_policy.alembic_runner import AlembicProcess
from suite_policy.database import (
    DatabaseUrl,
    create_own_database,
    drop_own_database,
    new_run_id,
)

pytestmark = pytest.mark.integration

VARIABLES = ("TEST_DATABASE_URL", "DATABASE_URL")


@pytest.fixture(autouse=True)
def developers_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process holds both variables, naming a database the runner must never be given."""
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql:///developer_database")
    monkeypatch.setenv("DATABASE_URL", "postgresql:///developer_database")


@pytest.fixture
def check_url(server: None) -> Iterator[DatabaseUrl]:
    url = create_own_database(DatabaseUrl(BASE), new_run_id(), "main_mig1")
    try:
        yield url
    finally:
        drop_own_database(url)


@pytest.fixture
def decoy(server: None) -> Iterator[DatabaseUrl]:
    name = f"suite_policy_decoy_{uuid.uuid4().hex}"
    execute(f'CREATE DATABASE "{name}"')
    try:
        yield DatabaseUrl(BASE).with_name(name)
    finally:
        execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _start(project: Project, url: DatabaseUrl | None) -> AlembicProcess:
    return AlembicProcess(project.config_path, project.root, url, VARIABLES, "5s")


def _query(url: DatabaseUrl, statement: str) -> list[tuple[object, ...]]:
    with psycopg.connect(url.libpq) as connection:
        return connection.execute(statement).fetchall()


def _versions(url: DatabaseUrl, table: str = "public.alembic_version") -> set[str]:
    return {str(row[0]) for row in _query(url, f"select version_num from {table}")}


def _tables(url: DatabaseUrl) -> set[str]:
    rows = _query(
        url, "select table_name from information_schema.tables where table_schema = 'public'"
    )
    return {str(row[0]) for row in rows}


def _columns(url: DatabaseUrl, table: str) -> set[str]:
    rows = _query(
        url,
        f"select column_name from information_schema.columns where table_name = '{table}'",
    )
    return {str(row[0]) for row in rows}


# --- undo -----------------------------------------------------------------------------------------

BASE_ONE = table_rev("base_one", (), "parents", "id integer primary key", file="0001_one.py")
BASE_TWO = table_rev("base_two", (), "others", "id integer primary key", file="0001_two.py")
BRANCH_A = column_rev("branch_a", ("base_one",), "parents", "left_side", "text", file="0002_a.py")
BRANCH_B = column_rev("branch_b", ("base_one",), "parents", "right_side", "text", file="0002_b.py")
JOINED = table_rev(
    "joined",
    ("branch_a", "branch_b"),
    "children",
    "id integer primary key, parent_id integer references parents (id)",
    file="0003_joined.py",
)
BRANCHED = (BASE_ONE, BASE_TWO, BRANCH_A, BRANCH_B, JOINED)


def test_undo_leaves_every_other_applied_revision_as_it_was(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    """A merge un-merges into its parents; a branch leaves the other branch; a second base leaves
    the first."""
    project = build_project(tmp_path, BRANCHED, models=None)

    with _start(project, check_url) as process:
        order = [revision.id for revision in process.chain().revisions]
        assert process.apply(order).ok
        assert _versions(check_url) == {"joined", "base_two"}

        merge = process.undo("joined")
        assert merge.ok, merge.error
        assert _versions(check_url) == {"branch_a", "branch_b", "base_two"}
        assert "children" not in _tables(check_url)

        branch = process.undo("branch_b")
        assert branch.ok, branch.error
        assert _versions(check_url) == {"branch_a", "base_two"}
        assert _columns(check_url, "parents") >= {"id", "left_side"}
        assert "right_side" not in _columns(check_url, "parents")

        second_base = process.undo("base_two")
        assert second_base.ok, second_base.error
        assert _versions(check_url) == {"branch_a"}
        assert "others" not in _tables(check_url)
        assert "parents" in _tables(check_url)


def test_undo_then_apply_again_gives_the_state_the_first_apply_gave(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    project = build_project(tmp_path, BRANCHED, models=None)

    with _start(project, check_url) as process:
        order = [revision.id for revision in process.chain().revisions]
        assert process.apply(order).ok
        before = (_versions(check_url), _tables(check_url), _columns(check_url, "parents"))
        assert process.undo("joined").ok
        assert process.apply(["joined"]).ok
        after = (_versions(check_url), _tables(check_url), _columns(check_url, "parents"))

    assert after == before


def test_undo_leaves_what_the_revision_names_in_depends_on_applied(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    first = table_rev("first_rev", (), "firsts", "id integer primary key", file="0001_first.py")
    second = table_rev("second_rev", (), "seconds", "id integer primary key", file="0001_second.py")
    third = table_rev(
        "third_rev",
        ("first_rev",),
        "thirds",
        "id integer primary key",
        depends=("second_rev",),
        file="0002_third.py",
    )
    project = build_project(tmp_path, (first, second, third), models=None)

    with _start(project, check_url) as process:
        order = [revision.id for revision in process.chain().revisions]
        assert order.index("second_rev") < order.index("third_rev")
        assert process.apply(order).ok
        assert _versions(check_url) == {"third_rev"}, "a dependency is taken up by the revision"

        assert process.undo("third_rev").ok

    assert _versions(check_url) == {"first_rev", "second_rev"}, "the dependency is applied again"
    assert "thirds" not in _tables(check_url)
    assert "seconds" in _tables(check_url)


def test_a_downgrade_that_raises_is_an_error_that_changes_nothing_and_the_runner_goes_on(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    refuses = Rev(
        "refusing",
        upgrade=sql("create table widgets (id integer primary key)"),
        downgrade="raise RuntimeError('refused: widgets are in use')",
        file="0001_refusing.py",
    )
    project = build_project(tmp_path, (refuses,), models=None)

    with _start(project, check_url) as process:
        assert process.apply(["refusing"]).ok
        reply = process.undo("refusing")
        assert not reply.ok
        assert "refused: widgets are in use" in reply.error
        assert _versions(check_url) == {"refusing"}, "the failed step did not touch the version"
        assert "widgets" in _tables(check_url)
        assert process.chain().heads == ("refusing",), "the runner answers the next command"


def test_undo_is_guarded_as_apply_is(
    tmp_path: Path, check_url: DatabaseUrl, decoy: DatabaseUrl
) -> None:
    """``env.py`` is right for the first command and elsewhere for the second: the second is
    stopped before its step runs, and names both databases."""
    prelude = """
        import pathlib

        _calls = pathlib.Path("env_calls.txt")
        _count = int(_calls.read_text()) if _calls.exists() else 0
        _calls.write_text(str(_count + 1))
    """
    env = env_source(
        f"({decoy.raw!r} if _count else os.environ['DATABASE_URL'])", models=False, prelude=prelude
    )
    project = build_project(
        tmp_path,
        (table_rev("0001", (), "widgets", "id integer primary key", file="0001_widgets.py"),),
        env=env,
        models=None,
    )

    with _start(project, check_url) as process:
        assert process.apply(["0001"]).ok
        reply = process.undo("0001")

    assert not reply.ok
    assert decoy.name in reply.error
    assert check_url.name in reply.error
    assert "widgets" in _tables(check_url), "the step did not run in the check's database"
    assert _versions(check_url) == {"0001"}
    assert _tables(decoy) == set(), "and nothing ran in the other one"
    assert project.downgrades() == []


# --- the version table in replies -----------------------------------------------------------------


def test_every_reply_that_ran_env_names_the_version_table(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    project = build_project(
        tmp_path,
        (table_rev("0001", (), "widgets", "id integer primary key", file="0001_widgets.py"),),
        models=None,
        env=env_source(models=False),
    )

    with _start(project, check_url) as process:
        applied = process.apply(["0001"])
        compared = process.check()
        undone = process.undo("0001")

    assert applied.version_table == "public.alembic_version"
    assert undone.version_table == "public.alembic_version"
    assert compared.version_table == "public.alembic_version"


def test_the_version_table_is_named_with_the_schema_and_the_name_env_gives_it(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    project = build_project(
        tmp_path,
        (table_rev("0001", (), "widgets", "id integer primary key", file="0001_widgets.py"),),
        models=None,
        env=CUSTOM_VERSION_ENV,
    )

    with _start(project, check_url) as process:
        applied = process.apply(["0001"])
        undone = process.undo("0001")

    assert applied.version_table == "meta.schema_history"
    assert undone.version_table == "meta.schema_history"
    assert _versions(check_url, "meta.schema_history") == set()


def test_the_replies_name_the_schema_alembics_table_is_in_when_a_revision_creates_the_first_one(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    project = build_project(tmp_path, (CREATES_THE_FIRST_SCHEMA,), models=None, env=SEARCH_PATH_ENV)

    with _start(project, check_url) as process:
        empty = process.apply([])
        applied = process.apply(["0001"])
        assert _versions(check_url, "public.alembic_version") == {"0001"}, "it is there"
        compared = process.check()
        undone = process.undo("0001")

    assert empty.version_table == "public.alembic_version"
    assert applied.version_table == "public.alembic_version"
    assert compared.version_table == "public.alembic_version"
    assert undone.version_table == "public.alembic_version"
    assert _versions(check_url, "public.alembic_version") == set()


# --- the marker, read from a source in its own encoding or from a revision without one ------------

MARKED = 'DESTRUCTIVE_DOWNGRADE = "{reason}"'


def _marked_chain(reason: str) -> tuple[Rev, ...]:
    return (
        table_rev(
            "marked",
            (),
            "marked",
            "id integer primary key",
            header=MARKED.format(reason=reason),
            file="0001_marked.py",
        ),
        table_rev("plain", ("marked",), "plains", "id integer primary key", file="0002_plain.py"),
    )


def _declare_encoding(project: Project, filename: str, encoding: str) -> None:
    """Rewrite a revision file in ``encoding``, with the line PEP 263 reads it by."""
    path = project.root / "migrations" / "versions" / filename
    text = f"# -*- coding: {encoding} -*-\n" + path.read_text(encoding="utf-8")
    path.write_bytes(text.encode(encoding))


def _ship_without_source(project: Project, filename: str) -> None:
    """Leave only the compiled file of a revision, where Alembic looks when ``sourceless`` is on."""
    source = project.root / "migrations" / "versions" / filename
    py_compile.compile(str(source), cfile=str(source.with_suffix(".pyc")), doraise=True)
    source.unlink()


NON_UTF8 = [
    ("latin-1", "the caf\u00e9 ledger is archived elsewhere"),
    ("iso-8859-15", "the ledger of 5 \u20ac and more is archived elsewhere"),
]


@pytest.mark.parametrize(("encoding", "reason"), NON_UTF8, ids=[name for name, _ in NON_UTF8])
def test_a_marker_in_a_source_that_declares_another_encoding_is_read_with_its_reason(
    tmp_path: Path, encoding: str, reason: str
) -> None:
    project = build_project(tmp_path, _marked_chain(reason), models=None)
    _declare_encoding(project, "0001_marked.py", encoding)
    with pytest.raises(UnicodeDecodeError):
        (tmp_path / "migrations" / "versions" / "0001_marked.py").read_text(encoding="utf-8")

    in_process = read_chain(project.config_path, tmp_path)
    with _start(project, None) as process:
        by_runner = process.chain()

    for chain in (in_process, by_runner):
        found = {revision.id: revision for revision in chain.revisions}
        assert found["marked"].deliberate == reason
        assert found["plain"].deliberate is None


def test_a_revision_shipped_without_source_declares_the_reason_through_the_module_attribute(
    tmp_path: Path,
) -> None:
    reason = "the audit trail before this revision is archived elsewhere"
    project = build_project(
        tmp_path, _marked_chain(reason), models=None, ini_extra="sourceless = true\n"
    )
    _ship_without_source(project, "0001_marked.py")
    assert not (tmp_path / "migrations" / "versions" / "0001_marked.py").exists()

    in_process = read_chain(project.config_path, tmp_path)
    with _start(project, None) as process:
        by_runner = process.chain()

    for chain in (in_process, by_runner):
        found = {revision.id: revision for revision in chain.revisions}
        assert set(found) == {"marked", "plain"}, "the chain is read as a whole"
        assert found["marked"].deliberate == reason
        assert found["marked"].has_downgrade
        assert found["plain"].deliberate is None


# --- the chain's new fields -----------------------------------------------------------------------

REASON = "the import log is rebuilt from the statements"
NESTED_HEADER = (
    f"class Holder:\n"
    f'    {DELIBERATE_MARK} = "not a declaration"\n\n'
    f"    def downgrade(self):\n"
    f"        pass"
)
FIELDS = (
    table_rev(
        "marked",
        (),
        "marked",
        "id integer primary key",
        header=f'{DELIBERATE_MARK} = "{REASON}"',
        file="0001_marked.py",
    ),
    table_rev("plain", (), "plains", "id integer primary key", file="0001_plain.py"),
    Rev(
        "bare",
        ("plain",),
        upgrade=sql("create table bares (id integer primary key)"),
        no_downgrade=True,
        file="0002_bare.py",
    ),
    table_rev(
        "dependent",
        ("bare",),
        "dependents",
        "id integer primary key",
        depends=("marked",),
        file="0003_dependent.py",
    ),
    Rev(
        "nested",
        ("dependent",),
        upgrade="pass",
        header=NESTED_HEADER,
        no_downgrade=True,
        file="0004_nested.py",
    ),
)


def _check_fields(chain_revisions: dict[str, Revision]) -> None:
    """The fields of the revisions of ``FIELDS``, whichever way the chain was read."""
    for revision, expected in {
        "marked": (REASON, True, ()),
        "plain": (None, True, ()),
        "bare": (None, False, ()),
        "dependent": (None, True, ("marked",)),
        "nested": (None, False, ()),
    }.items():
        found = chain_revisions[revision]
        assert (found.deliberate, found.has_downgrade, found.depends) == expected, revision


def test_a_chain_read_in_process_carries_the_marker_the_downgrade_and_the_dependencies(
    tmp_path: Path,
) -> None:
    project = build_project(tmp_path, FIELDS, models=None)

    chain = read_chain(project.config_path, tmp_path)

    _check_fields({revision.id: revision for revision in chain.revisions})


def test_a_chain_read_by_the_runner_carries_the_same_fields(tmp_path: Path) -> None:
    project = build_project(tmp_path, FIELDS, models=None)

    with _start(project, None) as process:
        chain = process.chain()

    _check_fields({revision.id: revision for revision in chain.revisions})
