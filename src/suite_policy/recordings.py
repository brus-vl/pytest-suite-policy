"""A provider answering from recordings of its real answers, on loopback.

See "Providers and the network" in the README.

The code under test goes through its real HTTP stack — its client, timeouts and headers — to a real
server on ``127.0.0.1`` and a free port, which the network gate lets through. Each test gets its own
server, so parallel runs never meet.

**Recordings** are JSON files, one answer (or one script of answers) per file::

    {
      "passport": {
        "taken_at": "2026-10-02",
        "api_version": "2024-06-01",
        "request": "POST /v1/charges, card 4242, sandbox account 7",
        "redacted": ["customer.email", "data[].card.number", "header:Set-Cookie"],
        "constructed": "only when it was not taken from the provider: why"
      },
      "request": {"method": "POST", "path": "/v1/charges"},
      "responses": [
        {"status": 429, "headers": {"Retry-After": "1"}, "json": {"error": "rate_limited"}},
        {"status": 200, "json": {"id": "ch_1", "status": "succeeded"}}
      ]
    }

``response`` may stand for a one-element ``responses``; a body is ``json`` or ``text``. Call *n*
to a route gets response *n*, and the last one answers every call after it, so "throttled, then
the retry succeeds" is two responses and no counter in the test.

**Every recording has a passport** — when it was taken, from which API version, by which
request — or it does not load. A recording that was not taken from the provider says so in
``constructed``, with the reason, for example an answer the provider's sandbox cannot be made
to give.

**What was hidden is listed and checked.** Recordings are committed, so a provider's real answer
loses its personal data and secrets before it is. ``redacted`` lists every field replaced by
``"REDACTED"`` — a key path into the JSON body, ``[]`` for every element of a list, or
``header:<name>`` — and is ``[]`` when the answer holds nothing to hide. The loader checks both
ways: every listed field is present and equals ``REDACTED`` (a field deleted instead of replaced
would later read as one the provider may leave out), and every ``REDACTED`` in the answers is
listed.

**A request no recording answers fails the test.** The server answers it ``501`` with a body naming
the request, and the fixture fails the test at teardown even when the code swallowed the error: an
unrecorded call is a call nobody has seen the provider answer.

Two lessons kept from the server this one was first written as: the server speaks
HTTP/1.0, so every handler thread ends with its response and shutdown leaves nothing running; and a
delay is an interruptible wait, so a server shut down while a handler waits does not hang. Not taken
over yet: failures of the network itself (a body that trickles, a body cut short, a dropped
connection).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

BIND_HOST = "127.0.0.1"
_PASSPORT_FIELDS = ("taken_at", "api_version", "request")
REDACTED = "REDACTED"
_HEADER = "header:"


class RecordingInvalid(ValueError):
    """A recording file that cannot be served: no passport, no route, or a malformed answer."""


@dataclass(frozen=True)
class Passport:
    taken_at: str
    api_version: str
    request: str
    redacted: tuple[str, ...] = ()
    constructed: str = ""


@dataclass(frozen=True)
class Answer:
    status: int = 200
    body: bytes = b""
    media_type: str | None = "application/json"
    headers: tuple[tuple[str, str], ...] = ()
    delay_seconds: float = 0.0


@dataclass(frozen=True)
class Recording:
    method: str
    path: str
    answers: tuple[Answer, ...]
    passport: Passport
    source: str


@dataclass(frozen=True)
class RecordedRequest:
    method: str
    path: str
    query: str
    headers: tuple[tuple[str, str], ...]
    body: bytes

    def header(self, name: str) -> str | None:
        wanted = name.lower()
        return next((value for sent, value in self.headers if sent.lower() == wanted), None)

    def json(self) -> object:
        return json.loads(self.body)


def _answer(raw: object, source: str) -> Answer:
    if not isinstance(raw, dict):
        raise RecordingInvalid(f"{source}: a response is an object")
    headers = raw.get("headers", {})
    if not isinstance(headers, dict):
        raise RecordingInvalid(f"{source}: headers are an object")
    if any(name.lower() in {"content-type", "content-length"} for name in headers):
        raise RecordingInvalid(f"{source}: Content-Type comes from the body kind, not from headers")
    if "json" in raw and "text" in raw:
        raise RecordingInvalid(f"{source}: a response has json or text, not both")
    media_type: str | None
    if "json" in raw:
        body, media_type = json.dumps(raw["json"]).encode(), "application/json"
    elif "text" in raw:
        body, media_type = str(raw["text"]).encode(), str(raw.get("media_type", "text/plain"))
    else:
        body, media_type = b"", None
    return Answer(
        status=int(raw.get("status", 200)),
        body=body,
        media_type=media_type,
        headers=tuple((str(name), str(value)) for name, value in headers.items()),
        delay_seconds=float(raw.get("delay_seconds", 0.0)),
    )


def _redacted_paths(node: object, path: str = "") -> Iterator[str]:
    """The path of every ``REDACTED`` value in a JSON body, list positions written as ``[]``."""
    if node == REDACTED:
        yield path
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _redacted_paths(value, f"{path}.{key}" if path else str(key))
    elif isinstance(node, list):
        for value in node:
            yield from _redacted_paths(value, f"{path}[]")


def _values_at(node: object, parts: list[str]) -> list[object] | None:
    """Every value at the path, or None when the path is missing anywhere it should be."""
    if not parts:
        return [node]
    part, rest = parts[0], parts[1:]
    every = part.endswith("[]")
    key = part.removesuffix("[]")
    if key:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    if not every:
        return _values_at(node, rest)
    if not isinstance(node, list) or not node:
        return None
    found: list[object] = []
    for element in node:
        values = _values_at(element, rest)
        if values is None:
            return None
        found.extend(values)
    return found


def _check_redaction(redacted: tuple[str, ...], responses: list[object], source: str) -> None:
    bodies = [item["json"] for item in responses if isinstance(item, dict) and "json" in item]
    headers = [
        (str(name).lower(), value)
        for item in responses
        if isinstance(item, dict) and isinstance(item.get("headers"), dict)
        for name, value in item["headers"].items()
    ]
    for path in redacted:
        if path.startswith(_HEADER):
            wanted = path.removeprefix(_HEADER).lower()
            values: list[object] = [value for name, value in headers if name == wanted]
        else:
            values = []
            for body in bodies:
                values.extend(_values_at(body, path.split(".")) or [])
        if not values:
            raise RecordingInvalid(
                f"{source}: passport.redacted names {path}, which no response has. Replace a "
                f"hidden value with {REDACTED!r} instead of deleting the field: a missing field "
                "reads later as one the provider may leave out"
            )
        kept = [value for value in values if value != REDACTED]
        if kept:
            raise RecordingInvalid(
                f"{source}: passport.redacted names {path}, but it still holds a value; "
                f"replace it with {REDACTED!r}"
            )
    listed = set(redacted) | {path.lower() for path in redacted if path.startswith(_HEADER)}
    unlisted = sorted(
        {path for body in bodies for path in _redacted_paths(body)}
        | {f"{_HEADER}{name}" for name, value in headers if value == REDACTED}
    )
    unlisted = [path for path in unlisted if path not in listed]
    if unlisted:
        raise RecordingInvalid(
            f"{source}: {REDACTED} at {', '.join(unlisted)} is not in passport.redacted; list "
            "every hidden field, so the next person to take this recording hides it too"
        )


def load_recording(path: Path) -> Recording:
    source = str(path)
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise RecordingInvalid(f"{source}: {error}") from error
    if not isinstance(raw, dict):
        raise RecordingInvalid(f"{source}: a recording is an object")
    passport = raw.get("passport")
    if not isinstance(passport, dict) or any(
        not str(passport.get(name, "")).strip() for name in _PASSPORT_FIELDS
    ):
        raise RecordingInvalid(
            f"{source}: every recording has a passport with {', '.join(_PASSPORT_FIELDS)}; "
            "a recording nobody can date or trace to a request cannot be checked against the "
            "provider"
        )
    request = raw.get("request")
    if not isinstance(request, dict) or not request.get("method") or not request.get("path"):
        raise RecordingInvalid(f"{source}: request needs method and path")
    responses = raw.get("responses", [raw["response"]] if "response" in raw else [])
    if not isinstance(responses, list) or not responses:
        raise RecordingInvalid(f"{source}: needs response or a non-empty responses list")
    redacted = passport.get("redacted")
    if not isinstance(redacted, list) or not all(isinstance(item, str) for item in redacted):
        raise RecordingInvalid(
            f"{source}: passport.redacted lists the fields replaced by {REDACTED!r} before the "
            "recording was committed, or is [] when the answer holds nothing to hide; a "
            "recording that does not say what it hid cannot be checked for what it leaks"
        )
    _check_redaction(tuple(redacted), responses, source)
    return Recording(
        method=str(request["method"]).upper(),
        path=str(request["path"]),
        answers=tuple(_answer(item, source) for item in responses),
        passport=Passport(
            taken_at=str(passport["taken_at"]),
            api_version=str(passport["api_version"]),
            request=str(passport["request"]),
            redacted=tuple(redacted),
            constructed=str(passport.get("constructed", "")),
        ),
        source=source,
    )


def load_recordings(*sources: Path | str) -> list[Recording]:
    """Every ``*.json`` under the given directories, and the given files themselves."""
    recordings: list[Recording] = []
    for source in sources:
        path = Path(source)
        files = sorted(path.rglob("*.json")) if path.is_dir() else [path]
        recordings.extend(load_recording(file) for file in files)
    return recordings


@dataclass
class RecordedServer:
    """One provider's double for one test; ``url`` is what the product's settings point at."""

    recordings: list[Recording]
    requests: list[RecordedRequest] = field(default_factory=list)
    unanswered: list[RecordedRequest] = field(default_factory=list)
    _calls: dict[tuple[str, str], int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _closing: threading.Event = field(default_factory=threading.Event)
    _http: ThreadingHTTPServer | None = None
    _thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        assert self._http is not None, "the server is not started"
        host, port = self._http.server_address[:2]
        return f"http://{host!s}:{port}"

    def start(self) -> RecordedServer:
        routes: dict[tuple[str, str], Recording] = {}
        for recording in self.recordings:
            key = (recording.method, recording.path)
            if key in routes:
                raise RecordingInvalid(
                    f"{recording.source} and {routes[key].source} both answer "
                    f"{recording.method} {recording.path}; one route, one script"
                )
            routes[key] = recording
        self._http = ThreadingHTTPServer((BIND_HOST, 0), _handler(self, routes))
        self._http.daemon_threads = True
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._closing.set()
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _take(self, request: RecordedRequest, routes: dict[tuple[str, str], Recording]) -> Answer:
        with self._lock:
            self.requests.append(request)
            recording = routes.get((request.method, request.path))
            if recording is None:
                self.unanswered.append(request)
                return Answer(
                    status=501,
                    body=f"no recording answers {request.method} {request.path}".encode(),
                    media_type="text/plain",
                )
            key = (request.method, request.path)
            call = self._calls.get(key, 0)
            self._calls[key] = call + 1
            return recording.answers[min(call, len(recording.answers) - 1)]


def _handler(
    server: RecordedServer, routes: dict[tuple[str, str], Recording]
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        # HTTP/1.0: every connection ends with its response, so no handler thread outlives it.
        protocol_version = "HTTP/1.0"

        def _serve(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            parts = urlsplit(self.path)
            request = RecordedRequest(
                method=self.command,
                path=parts.path,
                query=parts.query,
                headers=tuple(self.headers.items()),
                body=self.rfile.read(length) if length else b"",
            )
            answer = server._take(request, routes)
            if answer.delay_seconds and server._closing.wait(answer.delay_seconds):
                return
            self.send_response(answer.status)
            if answer.media_type is not None:
                self.send_header("Content-Type", answer.media_type)
            for name, value in answer.headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(answer.body)))
            self.end_headers()
            self.wfile.write(answer.body)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _serve

        def log_message(self, format: str, *args: object) -> None:
            return

    return Handler


@pytest.fixture
def suite_recorded_server() -> Iterator[Callable[..., RecordedServer]]:
    """Start a provider double from recording files or directories: ``server = make(path)``.

    Every server is stopped after the test, and a request none of its recordings answered fails
    the test.
    """
    servers: list[RecordedServer] = []

    def make(*sources: Path | str) -> RecordedServer:
        try:
            server = RecordedServer(load_recordings(*sources)).start()
        except RecordingInvalid as error:
            pytest.fail(f"suite-policy: {error}", pytrace=False)
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.stop()
    unanswered = [request for server in servers for request in server.unanswered]
    if unanswered:
        calls = ", ".join(f"{request.method} {request.path}" for request in unanswered)
        pytest.fail(
            f"suite-policy: the code called {calls}, which no recording answers. Record the "
            "provider's real answer (with its passport) before writing code against it.",
            pytrace=False,
        )
