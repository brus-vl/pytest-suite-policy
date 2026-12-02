"""Reference data stays as it was, checked after every test of the noisy run.

See "Reference data and footprints" in the README.

The noisy run (``--suite-noise``) adds extra rows to every reference table of the template
through the product's ``pytest_suite_reference_noise`` hook. Reference tables are the tables that
hold rows in the template; each process photographs their rows in its own copy before the first
test. After
every test that used the package's database fixtures — before the rollback, or before the
committed database is copied back — every photographed row must still be there, unchanged.

A test may add its own row to a reference table under a key no reference data will ever use (a
test-only currency code); that is rule 2 and passes. Deleting or rewriting a reference row fails
the test, whatever the reason.
"""

from __future__ import annotations

from collections import Counter

from suite_policy.footprint import literal, rows, short, tables

Photo = dict[str, Counter[int]]


def _hashes(target: object, names: list[str]) -> Photo:
    if not names:
        return {}
    parts = [f"SELECT {literal(name)}, hashtext(t::text) FROM {name} AS t" for name in names]
    photo: Photo = {name: Counter() for name in names}
    for name, digest in rows(target, " UNION ALL ".join(parts)):
        photo[str(name)][int(digest)] += 1
    return photo


def photograph(target: object) -> Photo:
    """Every row of every non-empty table of a freshly copied database: its reference data."""
    return {name: found for name, found in _hashes(target, tables(target)).items() if found}


def differences(target: object, photo: Photo) -> list[str]:
    now = _hashes(target, list(photo))
    problems = []
    for name, before in photo.items():
        missing = sum((before - now.get(name, Counter())).values())
        if missing:
            problems.append(f"{short(name)}: {missing} reference rows deleted or rewritten")
    return problems


def message(problems: list[str]) -> str:
    return (
        "suite-policy: this test changed reference data: "
        + "; ".join(problems)
        + ". A test looks reference rows up by their natural key, and creates what it needs under "
        "a key no reference data will ever use; it never rewrites or deletes reference rows "
        "(README: Reference data and footprints)."
    )
