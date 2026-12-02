"""A provider answers from recordings with passports, on loopback; an unrecorded call fails
(README: Providers and the network)."""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.integration

PASSPORT = {
    "taken_at": "2026-10-02",
    "api_version": "2024-06-01",
    "request": "POST /v1/charges, card 4242, sandbox",
    "redacted": [],
}

CHARGE = {
    "passport": PASSPORT,
    "request": {"method": "POST", "path": "/v1/charges"},
    "responses": [
        {"status": 429, "headers": {"Retry-After": "1"}, "json": {"error": "rate_limited"}},
        {"status": 200, "json": {"id": "ch_1", "status": "succeeded"}},
    ],
}

CLIENT = """
import json
import urllib.error
import urllib.request

def charge(base_url):
    request = urllib.request.Request(
        base_url + "/v1/charges", data=json.dumps({"amount": 100}).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer test"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()
"""


def _recordings(suite: pytest.Pytester, **files: dict[str, object]) -> None:
    directory = suite.mkdir("recordings")
    for name, content in files.items():
        (directory / f"{name}.json").write_text(json.dumps(content))
    suite.makepyfile(client=CLIENT)


def test_answers_follow_the_script_and_requests_are_kept(suite: pytest.Pytester) -> None:
    _recordings(suite, charge=CHARGE)
    suite.makepyfile(
        """
        import pytest
        from client import charge

        @pytest.mark.contract
        def test_retry_after_throttling(suite_recorded_server):
            provider = suite_recorded_server("recordings")
            assert charge(provider.url)[0] == 429
            assert charge(provider.url) == (200, {"id": "ch_1", "status": "succeeded"})
            assert charge(provider.url)[0] == 200
            assert [r.json() for r in provider.requests] == [{"amount": 100}] * 3
            assert provider.requests[0].header("authorization") == "Bearer test"
        """
    )
    suite.runpytest().assert_outcomes(passed=1)


def test_a_call_no_recording_answers_fails_even_when_the_code_swallows_it(
    suite: pytest.Pytester,
) -> None:
    _recordings(suite, charge=CHARGE)
    suite.makepyfile(
        """
        import urllib.request
        import pytest

        @pytest.mark.contract
        def test_calls_a_refund(suite_recorded_server):
            provider = suite_recorded_server("recordings")
            try:
                urllib.request.urlopen(provider.url + "/v1/refunds", data=b"{}", timeout=5)
            except Exception:
                pass
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*called POST /v1/refunds, which no recording answers*"])


def test_a_recording_without_a_passport_does_not_load(suite: pytest.Pytester) -> None:
    _recordings(suite, charge={key: value for key, value in CHARGE.items() if key != "passport"})
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.contract
        def test_x(suite_recorded_server):
            suite_recorded_server("recordings")
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*every recording has a passport*"])


def test_two_recordings_of_one_route_are_refused(suite: pytest.Pytester) -> None:
    _recordings(suite, charge=CHARGE, charge_again=CHARGE)
    suite.makepyfile(
        """
        import pytest

        @pytest.mark.contract
        def test_x(suite_recorded_server):
            suite_recorded_server("recordings")
        """
    )
    result = suite.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*both answer POST /v1/charges*"])


def test_parallel_tests_each_get_their_own_server(suite: pytest.Pytester) -> None:
    _recordings(suite, charge=CHARGE)
    suite.makepyfile(
        """
        import pytest
        from client import charge

        @pytest.mark.contract
        @pytest.mark.parametrize("n", range(4))
        def test_first_call_is_throttled(suite_recorded_server, n):
            provider = suite_recorded_server("recordings")
            assert charge(provider.url)[0] == 429
        """
    )
    suite.runpytest_subprocess("-n", "2").assert_outcomes(passed=4)
