"""The databases of the migration check are named so the stale cleanup recognises them."""

from __future__ import annotations

import dataclasses

import pytest

from suite_policy.database import IDENTIFIER_LIMIT, new_run_id, own_database_name, stale_names
from suite_policy.run import RunState

pytestmark = pytest.mark.unit

NOW = 1_700_000_000.0


def test_the_stale_cleanup_recognises_the_database_of_models_match_by_the_same_age_rule() -> None:
    old = new_run_id(now=NOW - 7 * 3600)
    fresh = new_run_id(now=NOW - 3600)
    names = [
        f"shop_test_{old}_gw0_mig2",
        f"shop_test_{old}_main_mig2",
        f"shop_test_{fresh}_gw1_mig2",  # younger than the limit
        f"other_test_{old}_gw0_mig2",  # another product's
        f"shop_test_{old}_gw0_mig3",  # not a name the package gives
        f"shop_test_{old}_mig2",  # no process
        f"shop_test_{old}_gw0_mig2_copy",  # something else that starts like one
    ]

    assert stale_names(names, "shop_test", NOW, hours=6) == [names[0], names[1]]


def test_a_shortened_base_keeps_the_suffix_of_the_check_and_is_still_recognised() -> None:
    old = new_run_id(now=NOW - 7 * 3600)
    base = "y" * 80
    name = own_database_name(base, old, "gw12_mig2")

    assert len(name.encode()) == IDENTIFIER_LIMIT
    assert name.endswith(f"_{old}_gw12_mig2")
    assert stale_names([name], base, NOW, hours=6) == [name]


def test_a_run_state_has_no_source_url_until_one_is_set() -> None:
    fields = {field.name: field for field in dataclasses.fields(RunState)}

    assert "base_url" in fields
    assert fields["base_url"].default is None
