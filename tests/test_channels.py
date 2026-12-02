"""Every outbound channel of the stand leads to a local receiver.

See "Providers and the network" in the README.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

PASSING = "import pytest\n\n@pytest.mark.unit\ndef test_x():\n    pass\n"


def _channels(suite: pytest.Pytester, channels: str) -> None:
    suite.makeconftest(f"def pytest_suite_outbound_channels():\n    return {channels}\n")
    suite.makepyfile(PASSING)


def test_a_channel_outside_the_machine_refuses_the_run(suite: pytest.Pytester) -> None:
    _channels(suite, '[("mail", "smtp://203.0.113.5:587"), ("push", "http://127.0.0.1:9100")]')
    result = suite.runpytest()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*the stand sends outside this machine: mail -> smtp://203.0.113.5:587.*"]
    )


def test_local_channels_pass_and_are_reported(suite: pytest.Pytester) -> None:
    _channels(
        suite,
        '[("mail", "smtp://127.0.0.1:1025"), ("sms", "localhost:9100"), '
        '("push", "/var/run/push.sock")]',
    )
    result = suite.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        ["*outbound channels of the stand, all local: mail -> smtp://127.0.0.1:1025, sms -> *"]
    )


def test_a_local_receiver_on_a_listed_host_passes(suite: pytest.Pytester) -> None:
    suite.makeini(
        "[pytest]\nstrict = true\nsuite_env_prefixes = none\nsuite_migrate = none\n"
        "suite_network_allow_hosts = 192.0.2.10\n"
    )
    _channels(suite, '[("mail", "smtp://192.0.2.10:1025")]')
    suite.runpytest().assert_outcomes(passed=1)


def test_a_product_without_channels_is_reported_so(suite: pytest.Pytester) -> None:
    suite.makepyfile(PASSING)
    result = suite.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*outbound channels of the stand: none declared by the product*"])
