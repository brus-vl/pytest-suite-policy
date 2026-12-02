"""Every outbound channel of the stand leads to a local receiver.

See "Providers and the network" in the README.

The network gate refuses connections from the test process. A test that drives a second process —
the product's engine, a worker, a scheduler — does not see what that process sends: its mail, push
messages and text messages go wherever its settings point, and one changed setting sends real mail
to real people from a test run. So the product names, through ``pytest_suite_outbound_channels()``,
every channel its stand sends through, read from the settings the second process really uses; the
run refuses to start when one of them is not local: loopback, a Unix socket, a test database host,
or a host listed in ``suite_network_allow_hosts`` (a local receiver such as Mailpit).
"""

from __future__ import annotations

import pytest

from suite_policy import network
from suite_policy.run import settings_of

_CHANNELS = pytest.StashKey[list[tuple[str, str, str]]]()


def _host(address: str) -> str:
    """The host of ``scheme://host:port/...``, ``host:port``, ``host`` or a Unix socket path."""
    if address.startswith("/"):
        return ""
    if "://" in address:
        from urllib.parse import urlsplit

        return urlsplit(address).hostname or ""
    host, colon, port = address.rpartition(":")
    if colon and port.isdigit():
        return host.strip("[]")
    return address


def _local(host: str, allowed: frozenset[str]) -> bool:
    if not host:
        return True
    addresses = network.addresses_of(host)
    return bool(addresses) and all(network.permitted(found, allowed) for found in addresses)


@pytest.hookimpl(trylast=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    if hasattr(config, "workerinput"):
        return
    declared = [
        (str(name), str(address))
        for answer in config.hook.pytest_suite_outbound_channels()
        for name, address in answer
    ]
    settings = settings_of(config)
    allowed = network.allowed_addresses(settings.database_env, settings.network_allow_hosts)
    checked = [(name, address, _host(address)) for name, address in declared]
    outside = [(name, address) for name, address, host in checked if not _local(host, allowed)]
    if outside:
        listed = ", ".join(f"{name} -> {address}" for name, address in outside)
        raise pytest.UsageError(
            f"suite-policy: the stand sends outside this machine: {listed}. Point every outbound "
            "channel of the stand at a local receiver (Mailpit for mail, a recorded provider for "
            "the rest), or list a local receiver's host in suite_network_allow_hosts "
            "(README: Providers and the network)."
        )
    config.stash[_CHANNELS] = checked


def summary_lines(config: pytest.Config) -> list[str]:
    checked = config.stash.get(_CHANNELS, None)
    if checked is None:
        return []
    if not checked:
        return ["outbound channels of the stand: none declared by the product"]
    listed = ", ".join(f"{name} -> {address}" for name, address, _ in checked)
    return [f"outbound channels of the stand, all local: {listed}"]
