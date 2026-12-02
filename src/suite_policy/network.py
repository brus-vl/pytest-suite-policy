"""The gate that keeps a test run off the internet.

"No network in tests" held by care fails the first time somebody forgets to pass a fake, and the
address reached is then somebody's live API. So the socket layer is patched for the whole run and
refuses every destination that is not on the allow-list.

**Three ways out.** ``connect`` and ``connect_ex``, and the datagram pair ``sendto``/``sendmsg``,
which carry their own destination and never pass through ``connect``.

**What stays open.** Loopback, so local fakes and mock servers work; Unix-domain sockets, which have
no route off the machine (allowed by family, since a path is not an address); the hosts named by
the test database variables; and the hosts a product lists in ``suite_network_allow_hosts``.

**Name resolution is not blocked.** What must be prevented is reaching a live service; a gate that
broke DNS would turn a clear refusal into an obscure resolver error. One residual gap is known: a
name is resolved to decide and resolved again by ``connect``, so a resolver answering differently
the second time is not caught. The threat here is a test reaching a live API by accident, not a
hostile resolver.

**Proving the gate.** Connect by address to ``UNROUTABLE_PROBE_ADDRESS`` (TEST-NET-1, RFC 5737):
nothing answers there even when the gate is broken, and no name is resolved, so the proof says the
same thing with and without DNS.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Protocol, cast
from urllib.parse import urlsplit

UNROUTABLE_PROBE_ADDRESS = "192.0.2.1"

_LOOPBACK_ADDRESSES = ("127.0.0.1", "::1")
_UNIX_FAMILY = getattr(socket, "AF_UNIX", None)
_ROUTABLE_FAMILIES = (socket.AF_INET, socket.AF_INET6)


class _Sender(Protocol):
    def __call__(self, sock: socket.socket, /, *args: object) -> int: ...


class OutboundConnectionRefused(RuntimeError):
    """A test tried to reach an address that is not on the allow-list.

    Deliberately not an ``OSError``: production code catches ``OSError`` around sockets and would
    swallow this into its own "provider unreachable" path, which is the failure the gate exists to
    make visible.
    """


def allowed_addresses(url_variables: Iterable[str], hosts: Iterable[str]) -> frozenset[str]:
    """Loopback, the hosts of the database URLs in ``url_variables``, and ``hosts``, resolved."""
    allowed = set(_LOOPBACK_ADDRESSES)
    names = list(hosts)
    for variable in url_variables:
        url = os.environ.get(variable)
        if url:
            host = urlsplit(url).hostname
            if host is not None:
                names.append(host)
    for name in names:
        allowed.update(addresses_of(name))
    return frozenset(allowed)


def is_installed() -> bool:
    """Whether the gate's patch is in force right now — a property of the socket layer itself."""
    return getattr(socket.socket.connect, "_is_the_outbound_gate", False) is True


@contextmanager
def block_outbound_connections(allowed: frozenset[str]) -> Iterator[None]:
    """Install the gate for the duration of the context, then restore exactly what it replaced.

    Re-entrant: an inner install remembers the outer patch and hands it back on the way out.
    """
    previous_connect = socket.socket.connect
    previous_connect_ex = socket.socket.connect_ex
    previous_sendto = socket.socket.sendto
    previous_sendmsg = socket.socket.sendmsg

    def guarded_connect(sock: socket.socket, address: object, /) -> None:
        _refuse_unless_allowed(sock, address, allowed)
        cast(Callable[[socket.socket, object], None], previous_connect)(sock, address)

    def guarded_connect_ex(sock: socket.socket, address: object, /) -> int:
        _refuse_unless_allowed(sock, address, allowed)
        return cast(Callable[[socket.socket, object], int], previous_connect_ex)(sock, address)

    def guarded_sendto(sock: socket.socket, /, *args: object) -> int:
        if args:
            _refuse_unless_allowed(sock, args[-1], allowed)
        return cast(_Sender, previous_sendto)(sock, *args)

    def guarded_sendmsg(sock: socket.socket, /, *args: object) -> int:
        if len(args) >= 4:
            _refuse_unless_allowed(sock, args[3], allowed)
        return cast(_Sender, previous_sendmsg)(sock, *args)

    guarded_connect._is_the_outbound_gate = True  # type: ignore[attr-defined]

    socket.socket.connect = guarded_connect  # type: ignore[method-assign, assignment]
    socket.socket.connect_ex = guarded_connect_ex  # type: ignore[method-assign, assignment]
    socket.socket.sendto = guarded_sendto  # type: ignore[method-assign, assignment]
    socket.socket.sendmsg = guarded_sendmsg  # type: ignore[method-assign, assignment]
    try:
        yield
    finally:
        socket.socket.connect = previous_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = previous_connect_ex  # type: ignore[method-assign]
        socket.socket.sendto = previous_sendto  # type: ignore[method-assign]
        socket.socket.sendmsg = previous_sendmsg  # type: ignore[method-assign]


def _refuse_unless_allowed(sock: socket.socket, address: object, allowed: frozenset[str]) -> None:
    if _UNIX_FAMILY is not None and sock.family == _UNIX_FAMILY:
        return
    if sock.family not in _ROUTABLE_FAMILIES:
        return
    if not isinstance(address, tuple) or not address:
        raise OutboundConnectionRefused(
            f"This test tried to connect an internet socket to {address!r}, an address the gate "
            "cannot read, and an address it cannot read is not one it may allow."
        )
    host = _hostname(address[0])
    for candidate in addresses_of(host):
        if permitted(candidate, allowed):
            continue
        raise OutboundConnectionRefused(
            f"This test tried to open a connection to {candidate} (asked for {host!r}). Tests do "
            "not call live services: serve a recorded response from loopback instead, or list "
            "the host in suite_network_allow_hosts if it is a local test service."
        )


def _hostname(host: object) -> str:
    if isinstance(host, str):
        return host
    if isinstance(host, bytes | bytearray | memoryview):
        try:
            return bytes(host).decode("ascii")
        except UnicodeDecodeError as error:
            raise OutboundConnectionRefused(
                f"This test tried to connect to a host the gate cannot read: {host!r}"
            ) from error
    raise OutboundConnectionRefused(
        f"This test tried to connect to a host of an unreadable kind: {host!r}"
    )


def permitted(candidate: str, allowed: frozenset[str]) -> bool:
    if candidate in allowed:
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def addresses_of(host: str) -> tuple[str, ...]:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return _resolve(host)
    return (host,)


def _resolve(host: str) -> tuple[str, ...]:
    try:
        answers = socket.getaddrinfo(host, None)
    except OSError:
        return ()
    return tuple(str(answer[4][0]) for answer in answers)
