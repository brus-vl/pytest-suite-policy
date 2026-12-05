"""The marker a revision declares a deliberate drop with, read from the source of its file.

``DESTRUCTIVE_DOWNGRADE`` is a module-level assignment of a non-empty string literal, plain or
annotated, read with ``ast`` and not by importing the module: anything else does not declare.
"""

from __future__ import annotations

import pytest

from suite_policy.alembic_chain import DELIBERATE_MARK, ChainUnreadable, deliberate_reason

pytestmark = pytest.mark.unit

REASON_TEXT = "the audit trail before this revision is archived elsewhere"


@pytest.mark.parametrize(
    "source",
    [
        f'{DELIBERATE_MARK} = "{REASON_TEXT}"\n',
        f'{DELIBERATE_MARK}: str = "{REASON_TEXT}"\n',
        f'"""A revision."""\nimport os\n\nrevision = "a"\n{DELIBERATE_MARK} = "{REASON_TEXT}"\n',
        f'{DELIBERATE_MARK} = (\n    "{REASON_TEXT[:10]}"\n    "{REASON_TEXT[10:]}"\n)\n',
    ],
    ids=["plain", "annotated", "among other code", "a literal over two lines"],
)
def test_a_module_level_assignment_of_a_string_declares_the_drop(source: str) -> None:
    assert deliberate_reason(source) == REASON_TEXT


@pytest.mark.parametrize(
    "source",
    [
        "",
        'revision = "a"\n',
        f'{DELIBERATE_MARK} = ""\n',
        f"{DELIBERATE_MARK} = 5\n",
        f"{DELIBERATE_MARK} = None\n",
        f"{DELIBERATE_MARK} = True\n",
        f'REASON = "x"\n{DELIBERATE_MARK} = REASON\n',
        f'{DELIBERATE_MARK} = "a" + "b"\n',
        f'{DELIBERATE_MARK} = f"{{1}} rebuilt"\n',
        f'def helper():\n    {DELIBERATE_MARK} = "x"\n',
        f'class Holder:\n    {DELIBERATE_MARK} = "x"\n',
        f'if True:\n    {DELIBERATE_MARK} = "x"\n',
        f'try:\n    {DELIBERATE_MARK} = "x"\nexcept Exception:\n    pass\n',
        f'for _ in range(1):\n    {DELIBERATE_MARK} = "x"\n',
        f'# {DELIBERATE_MARK} = "x"\n',
        f'"""{DELIBERATE_MARK} = "x\n"""\n',
        f'{DELIBERATE_MARK}S = "x"\n',
        f'MY_{DELIBERATE_MARK} = "x"\n',
    ],
    ids=[
        "empty source",
        "no marker",
        "empty string",
        "a number",
        "None",
        "a boolean",
        "a name",
        "a sum of strings",
        "an f-string",
        "inside a function",
        "inside a class",
        "inside a condition",
        "inside try",
        "inside a loop",
        "in a comment",
        "in a docstring",
        "a longer name",
        "a name that ends like it",
    ],
)
def test_what_is_not_a_module_level_string_assignment_declares_nothing(source: str) -> None:
    assert deliberate_reason(source) is None


@pytest.mark.parametrize(
    "source",
    [
        f'{DELIBERATE_MARK} = "one"\n{DELIBERATE_MARK} = "two"\n',
        f'{DELIBERATE_MARK} = "one"\n{DELIBERATE_MARK}: str = "two"\n',
        f'{DELIBERATE_MARK} = "one"\nimport os\n{DELIBERATE_MARK} = "one"\n',
    ],
    ids=["two plain", "plain and annotated", "the same reason twice"],
)
def test_two_module_level_assignments_make_the_chain_unreadable(source: str) -> None:
    with pytest.raises(ChainUnreadable):
        deliberate_reason(source)
