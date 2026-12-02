"""How a process names its database, and which databases count as its own leftovers."""

from __future__ import annotations

import pytest

from suite_policy.database import (
    IDENTIFIER_LIMIT,
    DatabaseUrl,
    new_run_id,
    own_database_name,
    stale_names,
)

pytestmark = pytest.mark.unit


def test_the_name_carries_the_run_and_the_process() -> None:
    assert own_database_name("shop_test", "t1abc_00ff", "gw3") == "shop_test_t1abc_00ff_gw3"


def test_a_long_base_is_shortened_and_the_suffix_kept() -> None:
    name = own_database_name("x" * 80, "t1abc_00ff", "gw12")
    assert len(name.encode()) <= IDENTIFIER_LIMIT
    assert name.endswith("_t1abc_00ff_gw12")


def test_a_multibyte_base_is_never_cut_inside_a_character() -> None:
    name = own_database_name("база" * 20, "t1abc_00ff", "main")
    assert len(name.encode()) <= IDENTIFIER_LIMIT
    name.encode().decode()


def test_the_run_id_is_readable_for_its_age() -> None:
    run = new_run_id(now=1_700_000_000)
    assert run.startswith("t")
    assert int(run[1:].split("_")[0], 36) == 1_700_000_000


def test_only_old_databases_of_this_base_are_stale() -> None:
    now = 1_700_000_000.0
    old = new_run_id(now=now - 7 * 3600)
    fresh = new_run_id(now=now - 3600)
    names = [
        f"shop_test_{old}_gw0",
        f"shop_test_{fresh}_gw0",
        f"other_test_{old}_gw0",
        "shop_test",
        f"shop_test_{old}_gw0_backup",
    ]
    assert stale_names(names, "shop_test", now, hours=6) == [f"shop_test_{old}_gw0"]


def test_a_shortened_base_is_still_recognised() -> None:
    now = 1_700_000_000.0
    run = new_run_id(now=now - 7 * 3600)
    base = "y" * 80
    name = own_database_name(base, run, "main")
    if len(name.encode()) == IDENTIFIER_LIMIT:
        assert stale_names([name], base, now, hours=6) == [name]


def test_the_url_keeps_the_driver_and_libpq_gets_it_without() -> None:
    url = DatabaseUrl("postgresql+psycopg://user:secret@db.local:5432/shop_test?sslmode=disable")
    renamed = url.with_name("shop_test_t1_00ff_main")
    assert renamed.raw.startswith("postgresql+psycopg://")
    assert renamed.name == "shop_test_t1_00ff_main"
    assert renamed.libpq.startswith("postgresql://user:secret@db.local:5432/shop_test_t1")
    assert "secret" not in url.redacted


def test_a_socket_url_has_a_name_too() -> None:
    assert DatabaseUrl("postgresql:///shop_test").name == "shop_test"
