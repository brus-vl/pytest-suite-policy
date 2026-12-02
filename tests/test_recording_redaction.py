"""A recording lists what it hid; the loader checks the list against the answer.

See "Providers and the network" in the README.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from suite_policy.recordings import RecordingInvalid, load_recording

pytestmark = pytest.mark.unit

PASSPORT = {
    "taken_at": "2026-10-02",
    "api_version": "2024-06-01",
    "request": "GET /v1/customers/7, sandbox",
    "redacted": ["customer.email", "cards[].number", "header:Set-Cookie"],
}

CUSTOMER = {
    "passport": PASSPORT,
    "request": {"method": "GET", "path": "/v1/customers/7"},
    "response": {
        "headers": {"set-cookie": "REDACTED"},
        "json": {
            "id": "cus_7",
            "customer": {"email": "REDACTED", "country": "UA"},
            "cards": [{"number": "REDACTED", "brand": "visa"}, {"number": "REDACTED"}],
        },
    },
}


def _write(path: Path, recording: dict[str, object]) -> Path:
    path.write_text(json.dumps(recording))
    return path


def _with(passport: dict[str, object] | None = None, body: object = None) -> dict[str, object]:
    recording: dict[str, object] = json.loads(json.dumps(CUSTOMER))
    if passport is not None:
        recording["passport"] = passport
    if body is not None:
        response = recording["response"]
        assert isinstance(response, dict)
        response["json"] = body
    return recording


def test_a_recording_that_lists_what_it_hid_loads(tmp_path: Path) -> None:
    recording = load_recording(_write(tmp_path / "customer.json", CUSTOMER))
    assert recording.passport.redacted == ("customer.email", "cards[].number", "header:Set-Cookie")


_BODY = CUSTOMER["response"]["json"]  # type: ignore[index]


@pytest.mark.parametrize(
    ("recording", "message"),
    [
        pytest.param(
            _with(passport={k: v for k, v in PASSPORT.items() if k != "redacted"}),
            "passport.redacted lists the fields replaced",
            id="no list",
        ),
        pytest.param(
            _with(body={**_BODY, "customer": {"country": "UA"}}),
            "names customer.email, which no response has",
            id="a field deleted instead of replaced",
        ),
        pytest.param(
            _with(body={**_BODY, "cards": [{"number": "REDACTED"}, {"brand": "visa"}]}),
            "names cards[].number, which no response has",
            id="one element of a list lost it",
        ),
        pytest.param(
            _with(body={**_BODY, "customer": {"email": "ann@example.com"}}),
            "names customer.email, but it still holds a value",
            id="a value left in",
        ),
        pytest.param(
            _with(body={**_BODY, "phone": "REDACTED"}),
            "REDACTED at phone is not in passport.redacted",
            id="hidden but not listed",
        ),
    ],
)
def test_a_recording_whose_list_and_answer_disagree_does_not_load(
    tmp_path: Path, recording: dict[str, object], message: str
) -> None:
    with pytest.raises(RecordingInvalid, match=re.escape(message)):
        load_recording(_write(tmp_path / "customer.json", recording))
