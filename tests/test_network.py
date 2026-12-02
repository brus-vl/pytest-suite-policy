"""Outbound connections are refused for the whole run; loopback and listed hosts stay open."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

REACHES_OUT = """
import socket
import pytest
from suite_policy import OutboundConnectionRefused

@pytest.mark.integration
def test_reaches_out():
    with socket.socket() as sock:
        sock.settimeout(0.2)
        with pytest.raises(OutboundConnectionRefused):
            sock.connect(("192.0.2.1", 443))
"""


def test_an_outbound_connection_is_refused(suite: pytest.Pytester) -> None:
    suite.makepyfile(REACHES_OUT)
    suite.runpytest().assert_outcomes(passed=1)


def test_a_datagram_is_refused_too(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import socket
        import pytest
        from suite_policy import OutboundConnectionRefused

        @pytest.mark.integration
        def test_udp():
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                with pytest.raises(OutboundConnectionRefused):
                    sock.sendto(b"x", ("192.0.2.1", 53))
        """
    )
    suite.runpytest().assert_outcomes(passed=1)


def test_the_refusal_is_not_an_os_error(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import socket
        import pytest

        @pytest.mark.integration
        def test_swallowed():
            try:
                with socket.socket() as sock:
                    sock.settimeout(0.2)
                    sock.connect(("192.0.2.1", 443))
            except OSError:
                pass
        """
    )
    suite.runpytest().assert_outcomes(failed=1)


def test_loopback_stays_open(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import socket
        import pytest

        @pytest.mark.integration
        def test_loopback():
            with socket.socket() as server:
                server.bind(("127.0.0.1", 0))
                server.listen()
                with socket.create_connection(server.getsockname(), timeout=1):
                    pass
        """
    )
    suite.runpytest().assert_outcomes(passed=1)


def test_the_gate_is_in_force_while_modules_are_imported(suite: pytest.Pytester) -> None:
    suite.makepyfile(
        """
        import pytest
        from suite_policy import is_installed

        INSTALLED_AT_IMPORT = is_installed()

        @pytest.mark.unit
        def test_import_time():
            assert INSTALLED_AT_IMPORT
        """
    )
    suite.runpytest().assert_outcomes(passed=1)


def test_a_listed_host_is_allowed(suite: pytest.Pytester) -> None:
    suite.makeini(
        """
        [pytest]
        strict = true
        suite_env_prefixes = none
        suite_network_allow_hosts = 192.0.2.1
        """
    )
    suite.makepyfile(
        """
        import socket
        import pytest

        @pytest.mark.integration
        def test_allowed():
            with socket.socket() as sock:
                sock.settimeout(0.2)
                with pytest.raises(OSError):
                    sock.connect(("192.0.2.1", 443))
        """
    )
    # In a subprocess: in-process, this test's own gate would still sit underneath the inner one.
    suite.runpytest_subprocess().assert_outcomes(passed=1)


def test_the_gate_holds_in_every_worker(suite: pytest.Pytester) -> None:
    suite.makepyfile(REACHES_OUT)
    suite.runpytest_subprocess("-n", "2").assert_outcomes(passed=1)
