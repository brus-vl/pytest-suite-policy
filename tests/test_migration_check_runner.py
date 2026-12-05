"""The chain as data, and Alembic driven from a second process bound to the check's database.

These are the contract of ``alembic_chain`` and ``alembic_runner`` on their own, without a pytest
run around them: what a chain reads as, what a command answers, and what the runner does when a
revision misbehaves.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import psycopg
import pytest
from alembic_projects import (
    ADD_COLOR,
    CREATE_WIDGETS,
    MODELS_WITH_COLOR,
    Project,
    Rev,
    build_project,
    env_source,
)
from postgres_server import BASE, execute

from suite_policy.alembic_chain import ChainUnreadable, read_chain
from suite_policy.alembic_runner import AlembicProcess, Reply, RunnerGone
from suite_policy.database import (
    DatabaseUrl,
    create_own_database,
    drop_own_database,
    new_run_id,
)

pytestmark = pytest.mark.integration

VARIABLES = ("TEST_DATABASE_URL", "DATABASE_URL")
PUBLIC_VERSION_TABLE = "public.alembic_version"
LINEAR = (CREATE_WIDGETS, ADD_COLOR)
BRANCHED = (
    Rev("base_one", file="0001_base_one.py"),
    Rev("base_two", file="0001_base_two.py"),
    Rev("branch_a", ("base_one",), file="0002_branch_a.py"),
    Rev("branch_b", ("base_one",), file="0002_branch_b.py"),
    Rev("joined", ("branch_a", "branch_b"), file="0003_joined.py"),
)
EXPLODES = Rev("b7e1c4", ("0001",), upgrade="op.execute('select 1/0')", file="0002_explode.py")


def _quiet(revisions: Sequence[Rev]) -> tuple[Rev, ...]:
    """The same revisions without the witness: some tests read a chain and touch no file."""
    return tuple(
        Rev(rev.id, rev.down, rev.upgrade, rev.downgrade, rev.file, rev.header, witness=False)
        for rev in revisions
    )


@pytest.fixture(autouse=True)
def developers_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process holds both variables, naming a database the runner must never be given."""
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql:///developer_database")
    monkeypatch.setenv("DATABASE_URL", "postgresql:///developer_database")


@pytest.fixture
def check_url(server: None) -> Iterator[DatabaseUrl]:
    url = create_own_database(DatabaseUrl(BASE), new_run_id(), "main_mig2")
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


def _start(project: Project, url: DatabaseUrl | None, lock_timeout: str = "5s") -> AlembicProcess:
    return AlembicProcess(project.config_path, project.root, url, VARIABLES, lock_timeout)


def _has_table(url: DatabaseUrl, table: str) -> bool:
    with psycopg.connect(url.libpq) as connection:
        row = connection.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()
    return row is not None and row[0] is not None


def _is_gone(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.1)
    return False


# --- the chain ---------------------------------------------------------------------------------


def _assert_a_readable_chain(chain_ids: list[str], downs: dict[str, tuple[str, ...]]) -> None:
    for position, revision in enumerate(chain_ids):
        for parent in downs[revision]:
            assert chain_ids.index(parent) < position, f"{revision} comes before {parent}"


def test_a_chain_is_read_in_the_order_alembic_applies_it_without_a_database(
    tmp_path: Path,
) -> None:
    project = build_project(tmp_path, _quiet(BRANCHED))

    with _start(project, None) as process:
        chain = process.chain()

    ids = [revision.id for revision in chain.revisions]
    assert sorted(ids) == sorted(rev.id for rev in BRANCHED)
    downs = {revision.id: revision.down for revision in chain.revisions}
    assert set(downs["joined"]) == {"branch_a", "branch_b"}
    assert downs["base_one"] == downs["base_two"] == ()
    _assert_a_readable_chain(ids, downs)
    assert set(chain.heads) == {"joined", "base_two"}
    files = {revision.id: revision.path for revision in chain.revisions}
    for rev in BRANCHED:
        path = files[rev.id]
        assert (path if path.is_absolute() else tmp_path / path).is_file()
        assert path.name == rev.file


def test_an_empty_chain_is_read_as_no_revisions_and_no_heads(tmp_path: Path) -> None:
    project = build_project(tmp_path, ())

    with _start(project, None) as process:
        chain = process.chain()

    assert chain.revisions == ()
    assert chain.heads == ()


def test_a_chain_is_read_from_the_root_the_command_line_would_run_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = build_project(tmp_path, _quiet(LINEAR), config="db/alembic.ini")
    monkeypatch.chdir(tmp_path.parent)

    chain = read_chain(project.config_path, tmp_path)

    assert [revision.id for revision in chain.revisions] == ["0001", "0002"]
    assert [revision.down for revision in chain.revisions] == [(), ("0001",)]
    assert chain.heads == ("0002",)


def test_a_revision_that_does_not_import_makes_the_chain_unreadable_with_its_error(
    tmp_path: Path,
) -> None:
    broken = Rev("broken_rev", file="0001_broken.py", header="raise RuntimeError('no import')")
    project = build_project(tmp_path, _quiet((broken,)))

    with _start(project, None) as process, pytest.raises(ChainUnreadable, match="no import"):
        process.chain()
    with pytest.raises(ChainUnreadable, match="no import"):
        read_chain(project.config_path, tmp_path)


def test_a_script_location_that_is_not_there_makes_the_chain_unreadable(tmp_path: Path) -> None:
    project = build_project(
        tmp_path, (), script_location="nowhere", write_scripts=False, models=None
    )

    with _start(project, None) as process, pytest.raises(ChainUnreadable):
        process.chain()


# --- apply and check ---------------------------------------------------------------------------


def test_apply_and_check_work_in_the_database_the_runner_was_given(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    project = build_project(tmp_path, LINEAR, models=MODELS_WITH_COLOR)

    with _start(project, check_url) as process:
        assert process.chain().heads == ("0002",)
        assert process.apply(["0001"]) == Reply(ok=True, version_table=PUBLIC_VERSION_TABLE)
        assert _has_table(check_url, "widgets")
        assert process.apply(["0002"]) == Reply(ok=True, version_table=PUBLIC_VERSION_TABLE), (
            "the second step builds on the first"
        )
        assert process.check() == Reply(ok=True, version_table=PUBLIC_VERSION_TABLE)

    seen = project.upgrades()
    assert [entry.revision for entry in seen] == ["0001", "0002"]
    assert {entry.database for entry in seen} == {check_url.name}
    assert _is_gone(seen[0].pid), "leaving the with block ends the runner"


def test_check_lists_what_the_models_have_and_the_migrations_do_not(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    project = build_project(tmp_path, (CREATE_WIDGETS,), models=MODELS_WITH_COLOR)

    with _start(project, check_url) as process:
        assert process.apply(["0001"]).ok
        reply = process.check()

    assert not reply.ok
    assert "add_column" in reply.error
    assert "color" in reply.error


def test_a_failed_apply_names_the_revision_whose_step_failed_and_the_runner_goes_on(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    never = Rev(
        "never_run",
        ("b7e1c4",),
        upgrade='op.create_table("gadgets", sa.Column("id", sa.Integer(), primary_key=True))',
        file="0003_never.py",
    )
    project = build_project(tmp_path, (CREATE_WIDGETS, EXPLODES, never))

    with _start(project, check_url) as process:
        reply = process.apply(["0001", "b7e1c4", "never_run"])
        assert process.chain().heads == ("never_run",), "the runner answers the next command"

    assert not reply.ok
    assert reply.revision == "b7e1c4"
    assert "division by zero" in reply.error
    assert not _has_table(check_url, "gadgets"), "no step after the failed one ran"


def test_the_runners_connection_carries_the_lock_timeout(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    project = build_project(tmp_path, (CREATE_WIDGETS,))

    with _start(project, check_url, lock_timeout="3s") as process:
        assert process.apply(["0001"]).ok

    assert [entry.lock_timeout for entry in project.upgrades()] == ["3s"]


def test_an_env_that_connects_elsewhere_is_refused_naming_both_databases(
    tmp_path: Path, check_url: DatabaseUrl, decoy: DatabaseUrl
) -> None:
    project = build_project(tmp_path, LINEAR, env=env_source(repr(decoy.raw)))

    with _start(project, check_url) as process:
        reply = process.apply(["0001", "0002"])

    assert not reply.ok
    assert decoy.name in reply.error
    assert check_url.name in reply.error
    assert not _has_table(decoy, "widgets")
    assert project.upgrades() == []


# --- a runner that misbehaves --------------------------------------------------------------------


def test_a_runner_that_exits_in_the_middle_of_a_command_raises_runner_gone_with_its_last_words(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    dies = Rev(
        "dying",
        ("0001",),
        upgrade="import sys\nprint('last words', file=sys.stderr, flush=True)\nos._exit(3)",
        file="0002_dies.py",
    )
    project = build_project(tmp_path, (CREATE_WIDGETS, dies))

    with _start(project, check_url) as process, pytest.raises(RunnerGone, match="last words"):
        process.apply(["0001", "dying"])


def test_only_the_last_lines_of_standard_error_are_kept(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    chatty = Rev(
        "chatty",
        ("0001",),
        upgrade=(
            "import sys\n"
            "for index in range(100000):\n"
            "    sys.stderr.write('noise line %d\\n' % index)\n"
            "sys.stderr.write('the tail marker\\n')\n"
            "sys.stderr.flush()\n"
            "raise RuntimeError('refused')"
        ),
        file="0002_chatty.py",
    )
    project = build_project(tmp_path, (CREATE_WIDGETS, chatty))

    with _start(project, check_url) as process:
        reply = process.apply(["0001", "chatty"])

    assert not reply.ok
    assert "the tail marker" in reply.error
    assert "noise line 0\n" not in reply.error
    assert len(reply.error) < 1_000_000


def _apply_in_background(
    process: AlembicProcess, revisions: Sequence[str], outcome: list[object]
) -> threading.Thread:
    def work() -> None:
        try:
            outcome.append(process.apply(revisions))
        except Exception as error:  # the test looks at what came of it
            outcome.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    return thread


def _wait_until(condition: Callable[[], bool], seconds: float = 30.0) -> bool:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_closing_ends_a_runner_that_is_in_the_middle_of_a_command(
    tmp_path: Path, check_url: DatabaseUrl
) -> None:
    sleeps = Rev("sleeping", upgrade="import time\ntime.sleep(300)", file="0001_sleeps.py")
    project = build_project(tmp_path, (sleeps,))
    process = _start(project, check_url)
    outcome: list[object] = []
    thread = _apply_in_background(process, ["sleeping"], outcome)
    closed = False
    try:
        assert _wait_until(lambda: bool(project.upgrades())), "the revision never started"
        pid = project.upgrades()[0].pid

        started = time.perf_counter()
        process.close()
        closed = True
        took = time.perf_counter() - started
    finally:
        if not closed:
            process.close()
        thread.join(15)

    assert took < 10, "close waits two seconds, terminates, and waits five more at the most"
    assert _is_gone(pid)
    assert not thread.is_alive()
    assert len(outcome) == 1
    assert isinstance(outcome[0], Exception), "the command that was running did not succeed"
