"""A PostgreSQL server of the process's own, for tests of server-wide state.

See "The database" in the README.

Transaction ids, snapshots, locks and ``pg_stat_activity`` are shared by every database on a
server. A test that waits for "every older transaction to end" on a shared server waits for other
people's runs and development servers too. ``suite_own_server_url`` starts a throwaway cluster for
the process the first time a test asks for it — ``initdb`` into a temporary directory, listening
only on ``127.0.0.1`` at a free port — migrates its database with ``suite_migrate`` when that is
set, and stops it at the end of the session. A test that needs it asks for the fixture, so it can
never run on a shared server.

The server's programs are found in ``SUITE_POLICY_PG_BIN``, then through ``pg_config --bindir``,
then on ``PATH``. Without them the test skips, which fails the run in CI like any skip of a
required kind.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from suite_policy import database
from suite_policy.run import settings_of, state_of

BIN_ENV = "SUITE_POLICY_PG_BIN"
_USER = "suite"
_DATABASE = "suite"


def _bin_directory() -> Path | None:
    configured = os.environ.get(BIN_ENV)
    if configured:
        return Path(configured)
    pg_config = shutil.which("pg_config")
    if pg_config:
        completed = subprocess.run(
            [pg_config, "--bindir"], capture_output=True, text=True, check=False
        )
        if completed.returncode == 0 and (Path(completed.stdout.strip()) / "initdb").exists():
            return Path(completed.stdout.strip())
    initdb = shutil.which("initdb")
    return Path(initdb).parent if initdb else None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


_LOCALE = "en_US.UTF-8"


def _run(arguments: list[str], what: str) -> None:
    # On macOS the postmaster refuses to start ("became multithreaded during startup") unless
    # LC_ALL names a valid locale; the cluster is created with the same one.
    environment = {**os.environ, "LC_ALL": _LOCALE}
    completed = subprocess.run(
        arguments, capture_output=True, text=True, check=False, env=environment
    )
    if completed.returncode != 0:
        output = (completed.stdout + completed.stderr).strip()
        raise RuntimeError(f"{what} failed ({completed.returncode}): {output[-2000:]}")


def _scheme(pytestconfig: pytest.Config) -> str:
    """Spell the URL as the product spells its own, driver part included."""
    source = state_of(pytestconfig).database_source
    raw = os.environ.get(source, "") if source else ""
    scheme = raw.partition("://")[0] if "://" in raw else ""
    return scheme or "postgresql"


@pytest.fixture(scope="session")
def suite_own_server_url(pytestconfig: pytest.Config) -> Iterator[str]:
    """The URL of a migrated database on a server nobody else uses."""
    directory = _bin_directory()
    if directory is None or not (directory / "initdb").exists():
        pytest.skip(f"no PostgreSQL server programs: set {BIN_ENV} to the directory with initdb")
    settings = settings_of(pytestconfig)
    root = Path(tempfile.mkdtemp(prefix="suite-pg-"))
    data = root / "data"
    port = _free_port()
    started = False
    try:
        _run(
            [
                str(directory / "initdb"),
                "-D",
                str(data),
                "-U",
                _USER,
                "--auth=trust",
                "--encoding=UTF8",
                f"--locale={_LOCALE}",
                "--no-sync",
            ],
            "initdb",
        )
        options = (
            f"-c listen_addresses=127.0.0.1 -c port={port} -c unix_socket_directories='' "
            "-c fsync=off -c synchronous_commit=off -c full_page_writes=off"
        )
        _run(
            [
                str(directory / "pg_ctl"),
                "-D",
                str(data),
                "-l",
                str(root / "server.log"),
                "-o",
                options,
                "-w",
                "start",
            ],
            "pg_ctl start",
        )
        started = True
        _run(
            [
                str(directory / "createdb"),
                "-h",
                "127.0.0.1",
                "-p",
                str(port),
                "-U",
                _USER,
                _DATABASE,
            ],
            "createdb",
        )
        url = f"{_scheme(pytestconfig)}://{_USER}@127.0.0.1:{port}/{_DATABASE}"
        if settings.migrate_command:
            database.migrate(
                url, settings.migrate_command, settings.database_env, str(pytestconfig.rootpath)
            )
        yield url
    except (RuntimeError, database.MigrationFailed) as error:
        pytest.fail(f"suite-policy: cannot start a server of its own: {error}", pytrace=False)
    finally:
        if started:
            subprocess.run(
                [str(directory / "pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "stop"],
                capture_output=True,
                check=False,
            )
        shutil.rmtree(root, ignore_errors=True)
