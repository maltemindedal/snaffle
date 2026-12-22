"""Test cases for the HTTP client class."""

from __future__ import annotations

import contextlib
import gzip
import importlib.util
import io
import mmap
import os
import random
import socket
import socketserver
import tempfile
import threading
import unittest
import weakref
from array import array
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar, NoReturn, cast
from unittest.mock import MagicMock, patch

import requests
from requests.adapters import HTTPAdapter
from requests.auth import HTTPDigestAuth
from tests._isolation import setUpModule  # noqa: F401
from typing_extensions import override
from urllib3.connectionpool import HTTPConnectionPool
from urllib3.exceptions import (
    ConnectTimeoutError,
    LocationParseError,
    ProtocolError,
    ReadTimeoutError,
    SSLError,
    UnrewindableBodyError,
)
from urllib3.util.retry import Retry

from snaffle.exceptions import HTTPClientError, HTTPConnectionError, ResponseError
from snaffle.http_client import HTTPClient

#: Patched where it is used, not where it is defined: `http_client` imports the
#: name. What it does with a body is `tests/test_download.py`'s business.
BUFFER_INTO = "snaffle.http_client.buffer_into"


def _adapter_of(client: HTTPClient, url: str = "http://x") -> Any:
    """Returns the adapter a client would send `url` through."""
    return client.session.get_adapter(url)


def _policy_for(attempts: int) -> Retry:
    """Returns the retry policy carried by a default client built for `attempts`.

    `attempts` counts total attempts, the same way `HTTPClient(retries=...)`
    does, not the way urllib3's `Retry.total` does, which is one fewer.
    """
    with HTTPClient(retries=attempts) as client:
        return cast(Retry, _adapter_of(client).max_retries)


class _RecordingAdapter(HTTPAdapter):
    """A transport that answers from memory and records what it was asked for.

    Mounted on a session handed to `HTTPClient`, it replaces the network without
    patching anything. It sits below `Session.request`, so a session's own
    machinery (header preparation, cookies, `raise_for_status` input) still
    runs. Give it a `failure` to raise that instead of answering.
    """

    def __init__(self, status: int = 200, failure: Exception | None = None) -> None:
        super().__init__()
        self.status = status
        self.failure = failure
        self.requests: list[requests.PreparedRequest] = []
        self.options: list[dict[str, Any]] = []
        self.responses: list[requests.Response] = []

    @override
    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: bool | str = True,
        cert: Any = None,
        proxies: Any = None,
    ) -> requests.Response:
        """Records the request and its transport options, then fails or answers."""
        self.requests.append(request)
        self.options.append({"stream": stream, "timeout": timeout, "proxies": proxies})
        if self.failure is not None:
            raise self.failure
        response = requests.Response()
        response.status_code = self.status
        response.url = request.url or ""
        response.request = request
        cast(Any, response)._content = b'{"ok": true}'
        self.responses.append(response)
        return response


def _session_over(adapter: HTTPAdapter) -> requests.Session:
    """Returns a session whose `http://` and `https://` requests use `adapter`."""
    session = requests.Session()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class _QuietHandler(BaseHTTPRequestHandler):
    """A keep-alive handler that does not log every request to stderr."""

    protocol_version = "HTTP/1.1"

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Discards the per-request log line the base class would print."""

    def send_body(self, code: int, body: bytes) -> None:
        """Sends one complete response, `Content-Length` included."""
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _LocalServerTestCase(unittest.TestCase):
    """Base for tests that need a real socket. Subclasses supply `handler`.

    A real server is the only way to observe some of what this package promises:
    retries happen below `Session.request`, and only a socket has a body to
    drain, so two test classes need one. The shared setup lives here rather
    than in both.
    """

    handler: ClassVar[type[BaseHTTPRequestHandler]]
    server: ClassVar[ThreadingHTTPServer]
    base_url: ClassVar[str]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        """Starts the subclass's handler on an ephemeral port."""

        class Server(ThreadingHTTPServer):
            @override
            def handle_error(self, request: Any, client_address: Any) -> None:
                """Swallows the disconnect tracebacks these tests provoke."""

        cls.server = Server(("127.0.0.1", 0), cls.handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    @override
    def tearDownClass(cls) -> None:
        """Shuts the server down and releases its port."""
        cls.server.shutdown()
        cls.server.server_close()


class TestHTTPClient(unittest.TestCase):
    """Test cases for the HTTP client class."""

    def test_no_proxy_matches_whole_domain_labels(self) -> None:
        """A sibling with a similar name must still use the configured proxy."""
        proxy = "http://127.0.0.1:8080"
        adapter = _RecordingAdapter()
        with (
            patch.dict(
                "os.environ", {"https_proxy": proxy, "no_proxy": "example.test"}
            ),
            # Keep system proxy exceptions out of the environment check.
            patch("requests.utils.proxy_bypass", return_value=False),
            HTTPClient() as client,
        ):
            client.session.mount("https://", adapter)
            for host, expected in (
                ("example.test", None),
                ("api.example.test", None),
                ("notexample.test", proxy),
            ):
                with self.subTest(host=host):
                    client.get(f"https://{host}/")
                    self.assertEqual(
                        adapter.options[-1]["proxies"].get("https"), expected
                    )

    def test_verb_methods_forward_their_own_method_url_and_kwargs(self) -> None:
        """Test each verb method sends its own method name, the URL and the kwargs.

        The seven wrappers carry no behaviour, so this is their whole contract,
        stated once instead of once per verb. Driving the loop from
        `ALLOWED_METHODS` also asserts every accepted method has a wrapper.

        Reading the request off the transport pins two things besides the
        delegation: the client's timeout reaches the transport, and no
        `stream=True` is added without a progress bar. Streaming would only hold
        the connection open for longer.
        """
        adapter = _RecordingAdapter()

        with HTTPClient(session=_session_over(adapter)) as client:
            for method in sorted(HTTPClient.ALLOWED_METHODS):
                with self.subTest(method=method):
                    adapter.requests.clear()
                    adapter.options.clear()
                    send = getattr(client, method.lower())

                    response = send(
                        "https://api.example.com", headers={"X-Verb": method}
                    )

                    self.assertEqual(response.status_code, 200)
                    (request,) = adapter.requests
                    self.assertEqual(request.method, method)
                    self.assertEqual(request.url, "https://api.example.com/")
                    self.assertEqual(request.headers["X-Verb"], method)
                    (options,) = adapter.options
                    self.assertEqual(options["timeout"], 30)
                    self.assertFalse(options["stream"])

    def test_get_request_connection_failure_maps_to_custom_exception(self) -> None:
        """Test a connection failure is mapped to the custom exception."""
        adapter = _RecordingAdapter(failure=requests.exceptions.ConnectionError("boom"))
        with (
            HTTPClient(session=_session_over(adapter)) as client,
            self.assertRaises(HTTPConnectionError),
        ):
            client.get("https://api.example.com")

    def test_retry_error_maps_to_connection_error(self) -> None:
        """Test adapter retry exhaustion is mapped to the connection exception."""
        adapter = _RecordingAdapter(failure=requests.exceptions.RetryError("exhausted"))
        with (
            HTTPClient(session=_session_over(adapter)) as client,
            self.assertRaises(HTTPConnectionError),
        ):
            client.get("https://api.example.com")

    @patch(BUFFER_INTO)
    def test_get_request_with_progress_streams_and_delegates_the_drain(
        self, mock_buffer_into: MagicMock
    ) -> None:
        """Test a progress-enabled GET streams and hands the body to `_download`."""
        adapter = _RecordingAdapter()

        with HTTPClient(show_progress=True, session=_session_over(adapter)) as client:
            response = client.get("https://api.example.com")

        self.assertIs(response, adapter.responses[0])
        self.assertTrue(adapter.options[0]["stream"])
        mock_buffer_into.assert_called_once_with(
            response,
            chunk_size=HTTPClient.DOWNLOAD_CHUNK_SIZE,
            min_size=HTTPClient.MIN_SIZE_FOR_PROGRESS,
            desc="Downloading https://api.example.com",
        )

    @patch(BUFFER_INTO)
    def test_get_request_without_progress_does_not_stream(
        self, mock_buffer_into: MagicMock
    ) -> None:
        """Test GET request without progress neither streams nor drains."""
        adapter = _RecordingAdapter()

        with HTTPClient(show_progress=False, session=_session_over(adapter)) as client:
            response = client.get("https://api.example.com")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(adapter.options[0]["stream"])
        mock_buffer_into.assert_not_called()

    @patch(BUFFER_INTO)
    def test_explicit_stream_suppresses_the_progress_drain(
        self, mock_buffer_into: MagicMock
    ) -> None:
        """Test `stream=True` wins over `show_progress`, leaving the body unread.

        `TestProgressAgainstRealServer` proves the same thing against a socket;
        this asserts the client asked for it.
        """
        adapter = _RecordingAdapter()

        with HTTPClient(show_progress=True, session=_session_over(adapter)) as client:
            client.get("https://api.example.com", stream=True)

        self.assertTrue(adapter.options[0]["stream"])
        mock_buffer_into.assert_not_called()

    @patch(BUFFER_INTO)
    def test_class_constant_overrides_reach_the_download(
        self, mock_buffer_into: MagicMock
    ) -> None:
        """Test the documented subclassing hook still tunes the download."""

        class SmallBarClient(HTTPClient):
            """A subclass with the documented class-attribute overrides applied."""

            DOWNLOAD_CHUNK_SIZE = 1024
            MIN_SIZE_FOR_PROGRESS = 1

        adapter = _RecordingAdapter()
        with SmallBarClient(
            show_progress=True, session=_session_over(adapter)
        ) as client:
            client.get("https://api.example.com")

        self.assertEqual(mock_buffer_into.call_args.kwargs["chunk_size"], 1024)
        self.assertEqual(mock_buffer_into.call_args.kwargs["min_size"], 1)

    def test_http_error_maps_to_response_error(self) -> None:
        """Test HTTP errors are mapped to the custom response exception."""
        adapter = _RecordingAdapter(status=500)

        with (
            HTTPClient(retries=1, session=_session_over(adapter)) as client,
            self.assertRaises(ResponseError),
        ):
            client.get("https://api.example.com")

    def test_unsupported_method_rejected(self) -> None:
        """Test an unsupported HTTP method raises before any network access."""
        client = HTTPClient()
        with self.assertRaises(ValueError):
            client.make_request("TRACE", "https://api.example.com")

    def test_init_rejects_non_positive_timeout(self) -> None:
        """Test timeout validation."""
        with self.assertRaises(ValueError):
            HTTPClient(timeout=0)

    def test_init_rejects_non_positive_retries(self) -> None:
        """Test retries validation."""
        with self.assertRaises(ValueError):
            HTTPClient(retries=0)


class _PatientClient(HTTPClient):
    """The subclassing pattern `docs/guides/using-as-a-library.md` documents."""

    def patience(self) -> str:
        """A method only the subclass has."""
        return "patient"


class TestSubclassing(unittest.TestCase):
    """What a subclass can rely on."""

    def test_a_with_block_keeps_the_subclass_type(self) -> None:
        """Test `with Sub() as client` is typed as `Sub`, not as `HTTPClient`.

        The assertion here is the type checker's: `ty check` runs over the
        tests, and it rejects `client.patience()` if `__enter__` is annotated as
        returning the base class. At run time the test passes either way.
        """
        with _PatientClient() as client:
            self.assertEqual(client.patience(), "patient")


class TestVerboseOutput(unittest.TestCase):
    """What `verbose=True` prints about a request before it is sent."""

    @staticmethod
    def _verbose_get(**kwargs: Any) -> tuple[str, _RecordingAdapter]:
        """Sends one verbose GET through a recording transport and returns its stdout."""
        adapter = _RecordingAdapter()
        stdout = io.StringIO()
        with (
            contextlib.redirect_stdout(stdout),
            HTTPClient(verbose=True, session=_session_over(adapter)) as client,
        ):
            client.get("http://example.test/", **kwargs)
        return stdout.getvalue(), adapter

    def test_a_request_without_secrets_is_printed_as_it_always_was(self) -> None:
        """Pin the line's shape, so redaction is known to change nothing else."""
        output, _ = self._verbose_get(headers={"X-Trace": "t-1"}, json={"k": "v"})

        self.assertEqual(
            output.splitlines()[0],
            "[VERBOSE] Sending GET request to http://example.test/ with "
            "{'headers': {'X-Trace': 't-1'}, 'json': {'k': 'v'}}",
        )

    def test_credential_headers_are_redacted_but_still_sent(self) -> None:
        """Test `Authorization`, `Proxy-Authorization` and `Cookie` are not echoed.

        Verbose output is what gets pasted into issues and CI logs, and it shares
        stdout with the response. The names are matched without regard to case.
        The request itself must still carry the real values.
        """
        headers = {
            "Authorization": "Bearer S3CR3T",
            "proxy-authorization": "Basic cHJveHk=",
            "COOKIE": "sid=abc123",
            "X-Trace": "t-1",
        }

        before = dict(headers)

        output, adapter = self._verbose_get(headers=headers)

        for secret in ("S3CR3T", "cHJveHk=", "abc123"):
            self.assertNotIn(secret, output)
        self.assertEqual(output.count("<redacted>"), 3)
        self.assertIn("'X-Trace': 't-1'", output)
        # Compared with a copy taken beforehand: redacting the caller's own dict
        # in place would change what is sent, and `headers` is that same dict.
        sent = adapter.requests[0].headers
        for name, value in before.items():
            self.assertEqual(sent[name], value)
        self.assertEqual(headers, before)

    def test_header_names_given_as_bytes_are_redacted_too(self) -> None:
        """Test `requests` accepts `bytes` for a header name, and so must redaction.

        `str(b"Authorization")` is `"b'Authorization'"`, which no name in the
        list matches, so such a header used to be printed in full.
        """
        headers = {
            b"Authorization": b"Bearer S3CR3T",
            b"COOKIE": b"sid=abc123",
            b"x-API-key": b"test-api-key",
        }
        before = dict(headers)

        output, adapter = self._verbose_get(headers=headers)

        self.assertNotIn("S3CR3T", output)
        self.assertNotIn("abc123", output)
        self.assertNotIn("test-api-key", output)
        self.assertEqual(output.count("<redacted>"), 3)
        sent = adapter.requests[0].headers
        self.assertEqual(sent["X-Api-Key"], b"test-api-key")
        self.assertEqual(sent["Authorization"], b"Bearer S3CR3T")
        self.assertEqual(sent["Cookie"], b"sid=abc123")
        self.assertEqual(headers, before)

    def test_the_proxies_argument_is_redacted_but_still_sent(self) -> None:
        """Test a proxy URL with a password in it is not echoed.

        `proxies={"https": "http://user:pw@host:3128"}` is how `requests` is
        given proxy credentials, and `Proxy-Authorization` is redacted already.
        """
        proxies = {"http": "http://user:hunter2@proxy.test:3128"}

        output, adapter = self._verbose_get(proxies=proxies)

        self.assertNotIn("hunter2", output)
        self.assertNotIn("proxy.test", output)
        self.assertEqual(adapter.options[0]["proxies"], proxies)

    def test_the_auth_and_cookies_arguments_are_redacted_but_still_sent(self) -> None:
        """Test credentials passed as `auth=` or `cookies=` are not echoed either."""
        output, adapter = self._verbose_get(
            auth=("user", "hunter2"), cookies={"sid": "abc123"}
        )

        self.assertNotIn("hunter2", output)
        self.assertNotIn("abc123", output)
        sent = adapter.requests[0].headers
        self.assertEqual(sent["Authorization"], "Basic dXNlcjpodW50ZXIy")
        self.assertEqual(sent["Cookie"], "sid=abc123")


class _Terminal(io.StringIO):
    """A stdout that reports being a terminal."""

    @override
    def isatty(self) -> bool:
        """Says this is a terminal."""
        return True


class TestVerboseErrorsOnATerminal(unittest.TestCase):
    """The exception text `verbose` prints can come from the server."""

    def test_a_server_chosen_error_cannot_drive_a_terminal(self) -> None:
        """Test control characters in a failure are escaped on every verbose line.

        `make_request` prints one line for each of three kinds of failure, and a
        line that lost its escaping would not show in the others.
        """
        cases = (
            (requests.exceptions.HTTPError, ResponseError),
            (requests.exceptions.ConnectionError, HTTPConnectionError),
            (requests.exceptions.RequestException, HTTPClientError),
        )
        for cause, raised in cases:
            with self.subTest(cause=cause.__name__):
                hostile = cause("failure: \x1b]0;pwned\x07")
                terminal = _Terminal()
                adapter = _RecordingAdapter(failure=hostile)

                with (
                    patch("sys.stdout", new=terminal),
                    HTTPClient(verbose=True, session=_session_over(adapter)) as client,
                    self.assertRaises(raised),
                ):
                    client.get("http://example.test/")

                self.assertNotIn("\x1b", terminal.getvalue())
                self.assertIn("\\x1b]0;pwned\\x07", terminal.getvalue())

    def test_the_callers_url_cannot_drive_a_terminal(self) -> None:
        """Test the request line escapes control characters, and only on a terminal.

        The URL can come from another program. Piped output keeps it as given.
        """
        url = "http://example.test/?\x1b]0;pwned\x07\x9b2J"
        for stdout, shown in (
            (_Terminal(), "http://example.test/?\\x1b]0;pwned\\x07\\x9b2J"),
            (io.StringIO(), url),
        ):
            with (
                self.subTest(terminal=stdout.isatty()),
                patch("sys.stdout", new=stdout),
                HTTPClient(
                    verbose=True, session=_session_over(_RecordingAdapter())
                ) as client,
            ):
                client.get(url)

                self.assertEqual(
                    stdout.getvalue().splitlines()[0],
                    f"[VERBOSE] Sending GET request to {shown} with {{}}",
                )


#: Each URL and how the client shows it. Those that hold no user information are
#: shown as given. The rest are odd shapes that still reveal a password.
SHOWN_URLS: dict[str | bytes, str] = {
    "http://USERX:PASSX@h.test/a?b=c#d": "http://h.test/a?b=c#d",
    "http://USERX@h.test:80/": "http://h.test:80/",
    "http://:PASSX@h.test/": "http://h.test/",
    "http://USERX:PASSX@[::1]:80/": "http://[::1]:80/",
    "http://USERX:PASSX@h.test/@scope/pkg?e=a@b.c": "http://h.test/@scope/pkg?e=a@b.c",
    " http://USERX:PASSX@h.test/": " http://h.test/",
    b"http://USERX:PASSX@h.test/": "b'http://h.test/'",
    # Characters that belong percent-encoded in a password.
    "http://USERX:PA@SSX@h.test/": "http://h.test/",
    "http://USERX:PA/SSX@h.test/": "http://<redacted>@h.test/",
    "http://USERX:PA?SSX@h.test/": "http://<redacted>@h.test/",
    "http://USERX:PA#SSX@h.test/": "http://<redacted>@h.test/",
    "http://USERX:PA\\SSX@h.test/": "http://<redacted>@h.test/",
    "http://USERX:PA@/SSX@h.test/": "http://<redacted>@h.test/",
    "http://USERX:PA SSX@h.test/": "http://h.test/",
    "http://USERX:PA\n\tSSX@h.test/": "http://h.test/",
    "http://USERX:%50A%2fSSX%20@h.test/": "http://h.test/",
    # A bad port, and a scheme that is missing, unknown or mistyped.
    "http://USERX:PASSX@h.test:99999/": "http://h.test:99999/",
    "http://USERX:PASSX@h.test:bad/": "http://h.test:bad/",
    "USERX:PASSX@h.test/": "h.test/",
    "USERX@h.test/": "h.test/",
    "//USERX:PASSX@h.test/": "//h.test/",
    "http:/USERX:PASSX@h.test/": "http:/h.test/",
    "http:USERX:PASSX@h.test/": "http:h.test/",
    " http:/USERX:PASSX@h.test/": " http:/h.test/",
    "http:/USERX:PA\nSSX@h.test/": "http:/h.test/",
    "htps:/USERX:PASSX@h.test/": "htps:/h.test/",
    "ftp://USERX:PASSX@h.test/": "ftp://h.test/",
    "http://USERX:PASSX@/": "http:///",
    # The host does not parse, so the rest may be a password. The cut is marked.
    "http://h.test:99999/@s/p": "http://<redacted>@s/p",
    "http://h.test:80a/?mail=a@b.c": "http://<redacted>@b.c",
    # No user information.
    "https://h.test/@scope/pkg": "https://h.test/@scope/pkg",
    "https://h.test:8080/@scope/pkg": "https://h.test:8080/@scope/pkg",
    "https://[::1]:8080/@scope": "https://[::1]:8080/@scope",
    "https://h.test?email=a@b.c": "https://h.test?email=a@b.c",
    "https://h.test/#a@b.c": "https://h.test/#a@b.c",
    "https://h.test//files@v1/x": "https://h.test//files@v1/x",
    "https://h.test/?next=http://a:b@c/": "https://h.test/?next=http://a:b@c/",
    "h.test/@scope/pkg": "h.test/@scope/pkg",
}


class _CredentialHandler(_QuietHandler):
    """Records the `Authorization` header and redirects to URLs with credentials."""

    seen: ClassVar[list[str | None]] = []
    locations: ClassVar[dict[str, str]] = {
        "/absolute": "http://LOCUSER:LOCPASS@{host}/missing",
        "/relative": "/missing",
        "/unknown-scheme": "ftp://LOCUSER:LOCPASS@{host}/",
        "/no-scheme": "LOCUSER:LOCPASS@{host}/",
        "/slash": "http://LOCUSER:LOCPA/SS@{host}/",
        "/bad-port": "http://LOCUSER:LOCPASS@127.0.0.1:bad/",
        # U+2100 becomes "a/c" under NFKC, which urllib.parse refuses.
        "/netloc": "http://LOCUSER:LOC\u2100PASS@{host}/",
    }

    def do_GET(self) -> None:
        """Redirects, or answers 200 for `/ok` and 401 for anything else."""
        self.seen.append(self.headers.get("Authorization"))
        location = self.locations.get(self.path)
        if location is None:
            self.send_body(200 if self.path == "/ok" else 401, b"x" * 100)
            return
        location = location.format(host=f"127.0.0.1:{self.connection.getsockname()[1]}")
        self.send_response(302)
        self.send_header("Location", location.encode().decode("latin-1"))
        self.send_header("Content-Length", "0")
        self.end_headers()


class _SmallBarClient(HTTPClient):
    """Draws a progress bar for any body."""

    MIN_SIZE_FOR_PROGRESS = 1


class TestUrlCredentials(_LocalServerTestCase):
    """A user name and password in a URL are sent but never shown.

    Error messages and verbose output are what gets pasted into issues and CI
    logs. `requests` and urllib3 put the URL in their own messages, in several
    spellings.
    """

    handler = _CredentialHandler
    #: Parts of every synthetic credential, whole or cut short by a parser.
    secrets = ("USERX", "PASS", "SSX", "'PA", "LOCUSER", "LOCPA")

    @override
    def setUp(self) -> None:
        """Forgets the requests of the previous test."""
        _CredentialHandler.seen.clear()

    def _get(
        self, url: str | bytes, raises: type[Exception] | None = None, **kwargs: Any
    ) -> tuple[str, str]:
        """Sends one verbose GET and returns all it printed and its error text."""
        output = io.StringIO()
        message = ""
        with (
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
            _SmallBarClient(
                timeout=5, retries=1, verbose=True, show_progress=True
            ) as client,
        ):
            try:
                client.get(cast(str, url), **kwargs)
            except HTTPClientError as error:
                self.assertIs(type(error), raises)
                message = str(error)
            else:
                self.assertIsNone(raises)
        return output.getvalue(), message

    def _assert_hidden(self, *texts: str) -> None:
        """Checks that no text holds any part of a credential."""
        for text in texts:
            for secret in self.secrets:
                self.assertNotIn(secret.lower(), text.lower())

    def _url(self, path: str, userinfo: str = "USERX:PASSX@") -> str:
        """Returns a URL on the test server that holds `userinfo`."""
        return self.base_url.replace("//", f"//{userinfo}") + path

    def test_a_download_hides_them_and_still_sends_them(self) -> None:
        """Test the request line and the progress label, and what the server gets."""
        output, _ = self._get(self._url("/ok"))

        self._assert_hidden(output)
        self.assertIn(f"Sending GET request to {self.base_url}/ok with", output)
        self.assertIn(f"Downloading {self.base_url}/ok", output)
        self.assertEqual(_CredentialHandler.seen, ["Basic VVNFUlg6UEFTU1g="])

    def test_an_error_status_hides_them(self) -> None:
        """Test a 401, also when `requests` percent-encodes the password anew."""
        for userinfo in ("USERX:PASSX@", "USERX:PA@SSX %2f%53\n\u00e9@", "USERX@"):
            with self.subTest(userinfo=userinfo):
                output, message = self._get(self._url("/401", userinfo), ResponseError)

                self._assert_hidden(output, message)
                self.assertTrue(message.endswith(f"for url: {self.base_url}/401"))
                self.assertIn(f"for url: {self.base_url}/401\n", output)

    def test_a_refused_connection_hides_them(self) -> None:
        """Test the message still names the host that refused."""
        with socket.create_server(("127.0.0.1", 0)) as listener:
            address = f"127.0.0.1:{listener.getsockname()[1]}"

        output, message = self._get(
            f"http://USERX:PASSX@{address}//files@v1", HTTPConnectionError
        )

        self._assert_hidden(output, message)
        self.assertIn(f"Failed to connect to http://{address}//files@v1: ", message)
        self.assertIn("exceeded with url: //files@v1 (", message)

    def test_a_redirect_hides_the_credentials_in_its_location(self) -> None:
        """Test a server's `Location` is cleaned in every message that repeats it.

        The caller never wrote these URLs, so nothing can look for them by name.
        """
        cases: dict[str, tuple[type[Exception], str]] = {
            "/absolute": (ResponseError, "/missing"),
            "/relative": (ResponseError, "/missing"),
            "/unknown-scheme": (HTTPClientError, "for 'ftp://127.0.0.1"),
            "/no-scheme": (HTTPClientError, "for '127.0.0.1"),
            "/slash": (HTTPClientError, "'<redacted>'"),
            "/bad-port": (HTTPClientError, "value as '"),
            "/netloc": (HTTPClientError, "netloc '<redacted>' contains"),
        }
        for path, (raises, kept) in cases.items():
            for userinfo in ("", "USERX:PASSX@"):
                with self.subTest(path=path, userinfo=userinfo):
                    output, message = self._get(self._url(path, userinfo), raises)

                    self._assert_hidden(output, message)
                    self.assertIn(kept, message)

    def test_a_proxy_password_is_hidden(self) -> None:
        """Test a proxy URL that cannot be parsed, which the target does not name."""
        for proxy in ("http://USERX:PASSX@h.test:99999", "http://USERX:PA/SSX@h.test"):
            with self.subTest(proxy=proxy):
                output, message = self._get(
                    f"{self.base_url}/ok", HTTPClientError, proxies={"http": proxy}
                )

                self._assert_hidden(output, message)
                self.assertIn("Failed to parse: ", message)

    def test_a_password_that_cannot_be_encoded_is_hidden(self) -> None:
        """Test the codec error does not quote the character it stopped at."""
        output, message = self._get(self._url("/ok", "USERX:\u20ac@"), HTTPClientError)

        self.assertNotIn("20ac", output + message)
        self.assertNotIn("\u20ac", output + message)
        self.assertIn("'latin-1' codec can't encode a character", message)

    def test_a_password_that_cannot_be_decoded_is_hidden(self) -> None:
        """Test the codec error does not quote the byte it stopped at."""
        output, message = self._get(b"http://USERX:\xffPASSX@h.test/", HTTPClientError)

        self._assert_hidden(output.partition("\n")[2], message)
        self.assertNotIn("0xff", message)
        self.assertIn("'utf-8' codec can't decode a byte", message)

    def test_a_password_in_a_bytes_url_is_hidden_when_quoted(self) -> None:
        """Test an error that quotes a `bytes` URL as text."""
        url = b'http:/USERX|PASSX"SSX@h.test/x y'
        output, message = self._get(url, HTTPClientError)

        self._assert_hidden(output, message)
        self.assertIn("No host supplied", message)

    def test_a_connection_error_hides_a_url_nobody_named(self) -> None:
        """Test text from an adapter that names neither the target nor a redirect."""
        failure = requests.ConnectionError(
            "tunnel through http://USERX:PASSX@proxy.test:80/ failed for a@b.c"
        )
        adapter = _RecordingAdapter(failure=failure)
        with (
            HTTPClient(session=_session_over(adapter)) as client,
            self.assertRaises(HTTPConnectionError) as caught,
        ):
            client.get("http://h.test/")

        self.assertEqual(
            str(caught.exception),
            "Failed to connect to http://h.test/: "
            "tunnel through http://proxy.test:80/ failed for a@b.c",
        )

    def test_a_cookie_that_cannot_be_sent_is_hidden(self) -> None:
        """Test an invalid cookie, which `http.client` quotes in its message."""
        output, message = self._get(
            f"{self.base_url}/ok", HTTPClientError, cookies={"id": "PASSX\nx"}
        )

        self._assert_hidden(output, message)
        self.assertIn("Invalid header value <redacted>", message)

    def test_a_password_fragment_quoted_by_a_parser_is_hidden(self) -> None:
        """Test two messages that depend on the Python version or the redirect."""
        for text in (
            "'PASSX' does not appear to be an IPv4 or IPv6 address",
            "Port could not be cast to integer value as 'PASSX'",
        ):
            with self.subTest(text=text):
                adapter = _RecordingAdapter(failure=ValueError(text))
                with (
                    HTTPClient(session=_session_over(adapter)) as client,
                    self.assertRaises(HTTPClientError) as caught,
                ):
                    client.get("http://h.test/")

                self.assertEqual(
                    str(caught.exception),
                    "Request failed: " + text.replace("PASSX", "<redacted>"),
                )

    def test_every_shape_of_url_is_shown_without_them(self) -> None:
        """Test the request line and any error, and that other text is kept.

        The transport answers from memory. Shapes that `requests` rejects first
        put its own error text through the same checks.
        """
        for url, shown in SHOWN_URLS.items():
            for failure in (None, requests.ConnectionError("refused")):
                with self.subTest(url=url, failure=failure):
                    output = io.StringIO()
                    adapter = _RecordingAdapter(status=404, failure=failure)
                    with (
                        contextlib.redirect_stdout(output),
                        HTTPClient(
                            verbose=True, session=_session_over(adapter)
                        ) as client,
                        self.assertRaises(HTTPClientError) as caught,
                    ):
                        client.get(cast(str, url))

                    message = str(caught.exception)
                    self._assert_hidden(output.getvalue(), message)
                    self.assertTrue(
                        output.getvalue().startswith(
                            f"[VERBOSE] Sending GET request to {shown} with {{}}\n"
                        ),
                        output.getvalue(),
                    )
                    if isinstance(caught.exception, HTTPConnectionError):
                        self.assertEqual(
                            message, f"Failed to connect to {shown}: refused"
                        )

    def test_a_malformed_host_without_credentials_is_still_named(self) -> None:
        """Test hiding what a parser quotes does not hide an ordinary typo."""
        label = "\u00fc" * 70
        cases = {
            "http://h.test:bad/": "'h.test:bad' is not a valid host or port",
            f"{self.base_url}/bad-port": "integer value as 'bad'",
            "http://USERX:PASSX@h.test:bad/": "'h.test:bad' is not a valid",
            "http://USERX:PASSX@h h.test/": "Host 'h h.test' contains invalid",
            "http://h.test:99999/@s/p": "Failed to parse: http://<redacted>@s/p",
            f"http://h.{label}.test/": f"Name '{label}' is not a valid",
            f"http://h.{label}:80/": f"Name '{label}' is not a valid",
            "http://USERX:PA/SSX@h.test/": "'<redacted>' is not a valid",
        }
        for url, kept in cases.items():
            with self.subTest(url=url):
                output, message = self._get(url, HTTPClientError)

                self._assert_hidden(output, message)
                self.assertIn(kept, message)


class TestSessionReuse(unittest.TestCase):
    """Test cases covering connection pooling and lifecycle."""

    def test_session_is_pooled_and_retry_configured(self) -> None:
        """Test adapters are mounted with pooling and a backoff retry policy."""
        client = HTTPClient(retries=4)
        adapter = _adapter_of(client, "https://api.example.com")

        self.assertEqual(adapter._pool_maxsize, HTTPClient.POOL_SIZE)
        retry = adapter.max_retries
        self.assertEqual(retry.total, 3)  # 4 total attempts
        self.assertGreater(retry.backoff_factor, 0)
        self.assertIn(503, retry.status_forcelist)
        self.assertNotIn(404, retry.status_forcelist)
        client.close()

    def test_requests_reuse_one_session(self) -> None:
        """Test repeated calls go through a single pooled session."""
        adapter = _RecordingAdapter()
        client = HTTPClient(session=_session_over(adapter))
        session = client.session

        for _ in range(3):
            client.get("https://api.example.com")

        self.assertIs(client.session, session)
        self.assertEqual(len(adapter.requests), 3)

    def test_context_manager_closes_session(self) -> None:
        """Test the context manager releases the connection pool on exit."""
        client = HTTPClient()
        with patch.object(client.session, "close") as mock_close:
            with client as entered:
                self.assertIs(entered, client)
                mock_close.assert_not_called()
            mock_close.assert_called_once()

    def test_client_stays_an_ordinary_object(self) -> None:
        """Test the client is still weak-referenceable and accepts attributes.

        An earlier revision added `__slots__` for a saving too small to measure
        and silently broke both of these for library users.
        """
        client = HTTPClient()
        weakref.ref(client)
        client.custom_attribute = "allowed"  # ty: ignore[missing-attribute]
        client.close()


class TestInjectedSession(unittest.TestCase):
    """Session injection substitutes the transport at the client's interface.

    `patch("requests.Session.request")` substitutes below this interface and
    above the adapter, so it cannot see a retry. A session passed to the
    constructor is substituted at the interface and keeps urllib3's machinery
    underneath it, which is what `TestRetryWithoutASocket` uses.
    """

    def test_an_injected_session_carries_the_request(self) -> None:
        """Test the client sends through the session it was given."""
        adapter = _RecordingAdapter()
        session = requests.Session()
        session.mount("https://", adapter)

        with HTTPClient(session=session) as client:
            self.assertIs(client.session, session)
            response = client.get("https://api.example.com/thing")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        self.assertEqual([request.method for request in adapter.requests], ["GET"])
        self.assertEqual(adapter.requests[0].url, "https://api.example.com/thing")

    def test_an_injected_session_is_not_closed(self) -> None:
        """Test a session the client did not build stays the caller's to close.

        The caller may be sharing it with other clients, so closing it here
        would pull the pool out from under them.
        """
        session = requests.Session()
        with patch.object(session, "close") as mock_close:
            with HTTPClient(session=session) as client:
                client.close()
            mock_close.assert_not_called()

    def test_an_injected_adapter_receives_the_original_upload(self) -> None:
        """A caller's adapter owns its upload and retry policy."""
        adapter = _RecordingAdapter()
        body = iter([b"hello"])
        with _session_over(adapter) as session, HTTPClient(session=session) as client:
            client.put("https://example.com/", data=body)
        self.assertIs(adapter.requests[0].body, body)
        self.assertEqual(list(body), [b"hello"])

    def test_retries_do_not_reach_an_injected_session(self) -> None:
        """Test `retries` configures the default session and nothing else.

        The retry policy lives on the session's adapters, so a caller who
        supplies a session supplies the policy along with it. A bare
        `requests.Session` mounts adapters that do not retry at all.
        """
        session = requests.Session()
        client = HTTPClient(retries=5, session=session)

        self.assertEqual(client.retries, 5)
        adapter = _adapter_of(client, "https://api.example.com")
        self.assertEqual(adapter.max_retries.total, 0)


class TestRetryPolicy(unittest.TestCase):
    """Retry behaviour exercised against the real urllib3 machinery.

    These avoid mocking `Session.request`: that mock sits above the
    adapter, so it cannot observe retries at all. An earlier revision claimed
    "a POST is never silently re-sent" on the strength of such a mock, and the
    claim was wrong: urllib3 filters read errors and statuses by method, but
    retries connection errors for every method.
    """

    def test_connection_errors_retry_for_non_idempotent_methods(self) -> None:
        """Test a POST is retried on connect failure: nothing reached the server."""
        retry = _policy_for(4)
        # Does not raise -> the attempt is retried.
        retry.increment(method="POST", error=ConnectTimeoutError())

    @staticmethod
    def _read_error() -> ReadTimeoutError:
        return ReadTimeoutError(cast(Any, None), "/", "read timed out")

    def test_read_errors_do_not_retry_for_non_idempotent_methods(self) -> None:
        """Test a POST is not replayed after a read failure: it may have landed."""
        retry = _policy_for(4)
        # urllib3 re-raises the original error rather than retrying.
        with self.assertRaises(ReadTimeoutError):
            retry.increment(method="POST", error=self._read_error())

    def test_read_errors_retry_for_idempotent_methods(self) -> None:
        """Test a GET is retried after a read failure."""
        retry = _policy_for(4)
        retry.increment(method="GET", error=self._read_error())

    def test_retryable_status_is_retried_only_for_idempotent_methods(self) -> None:
        """Test the 503 allowlist applies to GET but not to POST."""
        retry = _policy_for(4)
        self.assertTrue(retry.is_retry("GET", 503))
        self.assertFalse(retry.is_retry("POST", 503))

    def test_dead_end_status_is_never_retried(self) -> None:
        """Test a 404 is not retried for any method."""
        retry = _policy_for(4)
        self.assertFalse(retry.is_retry("GET", 404))
        self.assertFalse(retry.is_retry("POST", 404))


class _NoSocketPool(HTTPConnectionPool):
    """A real urllib3 pool whose every connection attempt fails, without a socket.

    urllib3 runs its retry loop inside `HTTPConnectionPool.urlopen`, so the loop
    only turns if the pool is real. `_new_conn` is the last step before a socket
    is opened; failing there counts attempts and opens nothing. It is private to
    urllib3, which is the price of watching the loop from outside.
    """

    def __init__(self, failure: Callable[[], Exception] | None = None) -> None:
        super().__init__("127.0.0.1", 9)
        self.attempts = 0
        self._failure = failure or (
            lambda: ConnectTimeoutError("no socket is opened by this test double")
        )

    @override
    def _new_conn(self) -> NoReturn:
        """Counts the attempt and fails it, by default as a connect timeout."""
        self.attempts += 1
        raise self._failure()


class _NoSocketAdapter(HTTPAdapter):
    """A real adapter, carrying a real retry policy, over `_NoSocketPool`."""

    def __init__(self, retry: Retry, pool: _NoSocketPool) -> None:
        super().__init__(max_retries=retry)
        self.no_socket_pool = pool

    @override
    def get_connection_with_tls_context(
        self,
        request: requests.PreparedRequest,
        verify: bool | str | None,
        proxies: Any = None,
        cert: Any = None,
    ) -> HTTPConnectionPool:
        """Hands `requests` the pool that never connects."""
        return self.no_socket_pool


class TestRetryWithoutASocket(unittest.TestCase):
    """Retry behaviour observed through an injected session, opening no socket.

    Retries happen below `Session.request` and above the socket, so neither a
    mock of the former nor an assertion about the `Retry` object shows them
    happening. Injecting a session lets a test put a double at the bottom of
    that gap instead of the top: the client's own policy, urllib3's real loop,
    and a pool that counts attempts. `TestRetryAgainstRealServer` proves the
    same behaviour end to end; this is the cheap version of the same question.
    """

    def _client(self, attempts: int, pool: _NoSocketPool) -> HTTPClient:
        """Returns a client sending through `pool` under the policy for `attempts`."""
        session = requests.Session()
        session.mount("http://", _NoSocketAdapter(_policy_for(attempts), pool))
        return HTTPClient(session=session)

    def test_post_is_retried_when_the_connection_never_opens(self) -> None:
        """Test a POST is re-attempted on connection failure: nothing was sent.

        This is the claim an earlier revision got wrong against a
        `Session.request` mock, checked here at the same cost as that mock.
        """
        pool = _NoSocketPool()
        # urllib3 logs a warning per retry; `assertLogs` captures it, which both
        # keeps the output clean and asserts the retry was announced.
        with (
            self.assertLogs("urllib3", "WARNING"),
            self._client(3, pool) as client,
            self.assertRaises(HTTPConnectionError),
        ):
            client.post("http://never.invalid/thing", json={"a": 1})

        self.assertEqual(pool.attempts, 3)

    def test_an_unclassified_transport_error_is_not_retried(self) -> None:
        """A TLS error gives the adapter no assurance that delivery failed."""
        for verb in ("POST", "PATCH", "PUT"):
            with self.subTest(verb=verb):
                pool = _NoSocketPool(lambda: SSLError("ambiguous delivery"))
                with (
                    self._client(2, pool) as client,
                    self.assertRaises(HTTPConnectionError) as caught,
                ):
                    client.make_request(verb, "http://never.invalid/", data=b"body")
                self.assertIsInstance(
                    caught.exception.__cause__, requests.exceptions.SSLError
                )
                self.assertEqual(pool.attempts, 1)

    def test_a_read_timeout_maps_by_method(self) -> None:
        """Test the documented mapping of a read timeout, for every verb.

        A method that may be replayed has its read timeout retried, and once the
        attempts are spent urllib3 raises `MaxRetryError`, which `requests` makes
        a `ConnectionError`: an `HTTPConnectionError`. `POST` and `PATCH` are never
        replayed after a read failure, so the `ReadTimeout` itself reaches the
        general case: an `HTTPClientError`.
        """

        def read_timeout() -> Exception:
            return ReadTimeoutError(cast(Any, None), "/", "read timed out")

        retried = ("get", "head", "put", "delete", "options")
        for verb in (*retried, "post", "patch"):
            with self.subTest(verb=verb), patch("urllib3.util.retry.time.sleep"):
                pool = _NoSocketPool(read_timeout)
                with self._client(3, pool) as client:
                    if verb in retried:
                        with (
                            self.assertLogs("urllib3", "WARNING"),
                            self.assertRaises(HTTPConnectionError),
                        ):
                            getattr(client, verb)("http://never.invalid/thing")
                        self.assertEqual(pool.attempts, 3)
                    else:
                        with self.assertRaises(HTTPClientError) as caught:
                            getattr(client, verb)("http://never.invalid/thing")
                        self.assertNotIsInstance(caught.exception, HTTPConnectionError)
                        self.assertEqual(pool.attempts, 1, "never replayed")

    def test_a_connect_timeout_is_a_connection_error_for_every_verb(self) -> None:
        """Test a connect timeout never reaches the general `HTTPClientError` case."""
        for verb in ("get", "head", "put", "delete", "options", "post", "patch"):
            with self.subTest(verb=verb), patch("urllib3.util.retry.time.sleep"):
                pool = _NoSocketPool()
                with (
                    self.assertLogs("urllib3", "WARNING"),
                    self._client(2, pool) as client,
                    self.assertRaises(HTTPConnectionError),
                ):
                    getattr(client, verb)("http://never.invalid/thing")

                self.assertEqual(pool.attempts, 2)

    def test_a_one_attempt_client_does_not_retry(self) -> None:
        """Test the attempt count follows the policy rather than the double."""
        pool = _NoSocketPool()
        with self._client(1, pool) as client, self.assertRaises(HTTPConnectionError):
            client.get("http://never.invalid/thing")

        self.assertEqual(pool.attempts, 1)


class TestRedirectCredentials(unittest.TestCase):
    """Only the original scheme, host and effective port can keep the API key."""

    def test_api_key_scope_on_redirect(self) -> None:
        """Check redirect preparation without making any network requests."""
        with HTTPClient() as client:
            client.session.trust_env = False
            previous = requests.Response()
            previous.request = requests.Request(
                "GET", "https://example.test/", headers={"x-api-key": "test-key"}
            ).prepare()
            for url, keep in (
                ("https://EXAMPLE.test:443/other", True),
                ("https://example.test:8443/", False),
                ("https://other.test/", False),
                ("http://example.test/", False),
            ):
                with self.subTest(url=url):
                    target = previous.request.copy()
                    target.url = url
                    client.session.rebuild_auth(target, previous)
                    self.assertEqual(
                        target.headers.get("X-Api-Key"), "test-key" if keep else None
                    )
            self.assertEqual(previous.request.headers["X-Api-Key"], "test-key")

    def test_an_upgrade_changes_the_origin_for_api_keys(self) -> None:
        """Requests keeps Authorization on this upgrade. API keys stay scoped."""
        with HTTPClient() as client:
            client.session.trust_env = False
            previous = requests.Response()
            previous.request = requests.Request(
                "GET",
                "http://example.test/",
                headers={"X-Api-Key": "test-key", "Authorization": "Bearer test-token"},
            ).prepare()
            target = previous.request.copy()
            target.url = "https://example.test/"
            client.session.rebuild_auth(target, previous)
            self.assertNotIn("X-Api-Key", target.headers)
            self.assertEqual(target.headers["Authorization"], "Bearer test-token")


class _AuthorizationHandler(_QuietHandler):
    """Records the path and `Authorization` header, and can redirect."""

    seen: ClassVar[list[tuple[str, str | None]]] = []
    #: Where `/to` redirects.
    target: ClassVar[str] = "/end"

    def do_GET(self) -> None:
        """Redirects `/to` to `target` and answers 200 for the rest."""
        self.seen.append((self.path, self.headers.get("Authorization")))
        if self.path != "/to":
            self.send_body(200, b"ok")
            return
        self.send_response(302)
        self.send_header("Location", self.target)
        self.send_header("Content-Length", "0")
        self.end_headers()


class TestNetrc(_LocalServerTestCase):
    """An `Authorization` header the caller sets wins over `~/.netrc`.

    `requests` replaces it with the entry for the host, without a message, so
    the server would see another identity than the caller chose.
    """

    handler = _AuthorizationHandler
    #: Basic credentials for netrc-user:synthetic and url-user:synthetic.
    from_netrc = "Basic bmV0cmMtdXNlcjpzeW50aGV0aWM="
    from_url = "Basic dXJsLXVzZXI6c3ludGhldGlj"

    @override
    def setUp(self) -> None:
        """Points `requests` at a netrc file with an entry for the test server."""
        _AuthorizationHandler.seen.clear()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name, "netrc")
        path.write_text("machine 127.0.0.1 login netrc-user password synthetic\n")
        environment = patch.dict(os.environ, NETRC=str(path))
        environment.start()
        self.addCleanup(environment.stop)

    def test_an_explicit_header_is_sent(self) -> None:
        """Test each way to set the header, and that the entry is used without one."""
        with_user = self.base_url.replace("//", "//url-user:synthetic@")
        cases: list[tuple[str, dict[Any, Any], str]] = [
            (self.base_url, {"Authorization": "Bearer mine"}, "Bearer mine"),
            (self.base_url, {"authorization": "Bearer mine"}, "Bearer mine"),
            (self.base_url, {b"Authorization": b"Bearer mine"}, "Bearer mine"),
            (self.base_url, {}, self.from_netrc),
            (self.base_url, {"X-Trace": "1"}, self.from_netrc),
            (self.base_url, {"Authorization": None}, self.from_netrc),
            # Without an entry, requests lets the URL win over the header.
            (with_user, {"Authorization": "Bearer mine"}, self.from_url),
            (with_user, {}, self.from_netrc),
        ]
        for url, headers, expected in cases:
            with self.subTest(url=url, headers=headers), HTTPClient() as client:
                _AuthorizationHandler.seen.clear()
                client.get(f"{url}/", headers=headers)
                self.assertEqual(_AuthorizationHandler.seen, [("/", expected)])

    def test_a_header_on_the_session_is_sent(self) -> None:
        """Test a default header counts, and that `auth=` still wins over both."""
        with HTTPClient() as client:
            client.session.headers["Authorization"] = "Bearer mine"
            client.get(f"{self.base_url}/")
            client.get(f"{self.base_url}/", auth=("url-user", "synthetic"))

        self.assertEqual(
            _AuthorizationHandler.seen, [("/", "Bearer mine"), ("/", self.from_url)]
        )

    def test_a_redirect_keeps_the_header_at_its_host_only(self) -> None:
        """Test the entry applies again once `requests` drops the header."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), _AuthorizationHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        elsewhere = f"http://127.0.0.1:{server.server_port}"
        for target, expected in (
            ("/end", "Bearer mine"),
            (f"{elsewhere}/end", self.from_netrc),
        ):
            with (
                self.subTest(target=target),
                patch.object(_AuthorizationHandler, "target", target),
                HTTPClient() as client,
            ):
                _AuthorizationHandler.seen.clear()
                client.get(
                    f"{self.base_url}/to",
                    headers={"Authorization": "Bearer mine"},
                )
                self.assertEqual(
                    _AuthorizationHandler.seen,
                    [("/to", "Bearer mine"), ("/end", expected)],
                )

    def test_the_callers_request_object_is_not_changed(self) -> None:
        """Test a `Request` prepared through the session can be used again."""
        request = requests.Request(
            "GET", f"{self.base_url}/", headers={"Authorization": "Bearer mine"}
        )
        with HTTPClient() as client:
            prepared = client.session.prepare_request(request)

        self.assertEqual(prepared.headers["Authorization"], "Bearer mine")
        self.assertIsNone(request.auth)


class _UploadHandler(_QuietHandler):
    """Records the whole upload before asking for a retry or a redirect."""

    uploads: ClassVar[list[tuple[str, bytes]]] = []

    def _body(self) -> bytes:
        """Read the fixed-length or chunked body that requests sends."""
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers["Content-Length"]))
        body = bytearray()
        while size := int(self.rfile.readline(), 16):
            body.extend(self.rfile.read(size))
            self.rfile.readline()
        self.rfile.readline()
        return bytes(body)

    def do_PUT(self) -> None:
        """The second attempt succeeds even if it sent the wrong bytes."""
        self.uploads.append((self.path, self._body()))
        if self.path == "/disconnect" and len(self.uploads) == 1:
            self.close_connection = True
        elif self.path in ("/307", "/308"):
            self.send_response(int(self.path[1:]))
            self.send_header("Location", "/target")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/retry" and len(self.uploads) == 1:
            self.send_body(503, b"")
        else:
            self.send_body(200, b"")

    do_POST = do_PUT
    do_PATCH = do_PUT


class TestUploadReplay(_LocalServerTestCase):
    """A repeat must send the original bytes or stop before the next request."""

    handler = _UploadHandler
    uploads: ClassVar[list[tuple[str, bytes]]] = _UploadHandler.uploads

    @override
    def setUp(self) -> None:
        self.uploads.clear()

    def test_an_iterator_cannot_be_retried_as_an_empty_put(self) -> None:
        """The adapter must stop a second PUT even if the server would accept it."""
        with (
            HTTPClient(retries=2) as client,
            self.assertRaises(HTTPClientError) as caught,
        ):
            client.put(self.base_url + "/retry", data=iter([b"hel", b"lo"]))
        self.assertIsInstance(caught.exception.__cause__, UnrewindableBodyError)
        self.assertEqual(self.uploads, [("/retry", b"hello")])

    def test_redirects_cannot_replay_an_iterator(self) -> None:
        """Requests can follow a redirect even with adapter retries disabled."""
        with HTTPClient(retries=1) as client:
            for method, path in (("PUT", "/307"), ("POST", "/308"), ("PATCH", "/307")):
                with self.subTest(method=method):
                    self.uploads.clear()
                    with self.assertRaises(HTTPClientError) as caught:
                        client.make_request(
                            method, self.base_url + path, data=iter([b"hello"])
                        )
                    self.assertIsInstance(
                        caught.exception.__cause__,
                        requests.exceptions.UnrewindableBodyError,
                    )
                    self.assertEqual(self.uploads, [(path, b"hello")])

    def test_a_redirect_cannot_replay_a_memory_map(self) -> None:
        """An `mmap` can seek, but requests records no position to rewind it to."""
        with mmap.mmap(-1, 5) as data:
            data[:] = b"hello"
            with (
                HTTPClient(retries=1, timeout=1) as client,
                self.assertRaises(HTTPClientError) as caught,
            ):
                client.post(self.base_url + "/307", data=data)
        self.assertIsInstance(
            caught.exception.__cause__, requests.exceptions.UnrewindableBodyError
        )
        self.assertEqual(self.uploads, [("/307", b"hello")])

    def test_a_reader_without_tell_cannot_be_replayed_after_a_lost_reply(self) -> None:
        """The server can read the entire upload before the connection breaks."""

        class Reader:
            def __init__(self) -> None:
                self.read = io.BytesIO(b"hello").read

        with (
            HTTPClient(retries=2) as client,
            self.assertLogs("urllib3", "WARNING"),
            self.assertRaises(HTTPClientError) as caught,
        ):
            client.put(self.base_url + "/disconnect", data=Reader())
        self.assertIsInstance(caught.exception.__cause__, UnrewindableBodyError)
        self.assertEqual(self.uploads, [("/disconnect", b"hello")])

    def test_a_single_send_still_accepts_an_iterator(self) -> None:
        """An explicit redirect opt-out returns the original redirect response."""
        with HTTPClient(retries=1) as client:
            response = client.put(
                self.base_url + "/307", data=iter([b"hello"]), allow_redirects=False
            )
            self.assertEqual(response.status_code, 307)
            self.assertEqual(
                client.put(self.base_url + "/ok", data=iter([b"ok"])).status_code, 200
            )
        self.assertEqual(self.uploads, [("/307", b"hello"), ("/ok", b"ok")])

    def test_connect_failure_leaves_the_iterator_available(self) -> None:
        """A failure before transmission still permits a complete upload."""
        connect = HTTPConnectionPool._new_conn
        attempts = 0

        def fail_once(pool: HTTPConnectionPool) -> Any:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectTimeoutError("no connection")
            return connect(pool)

        with (
            HTTPClient(retries=2) as client,
            patch.object(HTTPConnectionPool, "_new_conn", fail_once),
            self.assertLogs("urllib3", "WARNING"),
        ):
            response = client.post(self.base_url + "/ok", data=iter([b"hello"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(attempts, 2)
        self.assertEqual(self.uploads, [("/ok", b"hello")])

    def test_replays_keep_bytes_and_the_original_file_offset(self) -> None:
        """A seekable stream can start part-way through a file."""
        with HTTPClient(retries=2) as client:
            for path, target in (("/retry", "/retry"), ("/308", "/target")):
                with io.BytesIO(b"skiphello") as stream:
                    stream.seek(4)
                    for data in (b"hello", array("B", b"hello"), stream):
                        with self.subTest(path=path, body=type(data).__name__):
                            self.uploads.clear()
                            response = client.put(self.base_url + path, data=data)
                            self.assertEqual(response.status_code, 200)
                            self.assertEqual(
                                self.uploads, [(path, b"hello"), (target, b"hello")]
                            )


class _CountingHandler(_QuietHandler):
    """Answers `/flaky` with a 503 and everything else with a 404, counting hits."""

    hits: ClassVar[list[str]] = []
    #: One entry per TCP connection that reached the server, by client port.
    peers: ClassVar[set[tuple[str, int]]] = set()

    def _reply(self) -> None:
        """Records the request and answers it without ever succeeding."""
        self.hits.append(f"{self.command} {self.path}")
        self.peers.add(self.client_address)
        self.send_body(503 if self.path == "/flaky" else 404, b"{}")

    do_GET = _reply
    do_POST = _reply


class TestRetryAgainstRealServer(_LocalServerTestCase):
    """End-to-end retry behaviour against a real socket, counting real requests."""

    handler = _CountingHandler
    hits: ClassVar[list[str]] = _CountingHandler.hits
    peers: ClassVar[set[tuple[str, int]]] = _CountingHandler.peers

    @override
    def setUp(self) -> None:
        self.hits.clear()
        self.peers.clear()

    def test_get_on_503_is_retried(self) -> None:
        """Test a transient status really is re-sent for an idempotent method."""
        with HTTPClient(retries=3) as client, self.assertRaises(ResponseError):
            client.get(f"{self.base_url}/flaky")
        self.assertEqual(len(self.hits), 3, self.hits)

    def test_post_on_503_is_not_retried(self) -> None:
        """Test a transient status is not replayed for a non-idempotent method."""
        with HTTPClient(retries=3) as client, self.assertRaises(ResponseError):
            client.post(f"{self.base_url}/flaky", json={"a": 1})
        self.assertEqual(len(self.hits), 1, self.hits)

    def test_404_is_requested_once(self) -> None:
        """Test a dead-end status costs exactly one round trip."""
        with HTTPClient(retries=3) as client, self.assertRaises(ResponseError):
            client.get(f"{self.base_url}/missing")
        self.assertEqual(len(self.hits), 1, self.hits)

    def test_connection_is_reused_across_requests(self) -> None:
        """Test the pooled session survives across calls to the same host."""
        with HTTPClient(retries=1) as client:
            pool = client.session.get_adapter(self.base_url)
            for _ in range(4):
                with self.assertRaises(ResponseError):
                    client.get(f"{self.base_url}/missing")
            self.assertIs(client.session.get_adapter(self.base_url), pool)
        self.assertEqual(len(self.hits), 4)
        self.assertEqual(len(self.peers), 1, "one TCP connection, reused")

    def test_a_streamed_error_response_releases_its_connection(self) -> None:
        """Test a failing GET with a progress bar still returns its connection.

        Regression: `show_progress` sends a GET as `stream=True`, and a 4xx or
        5xx was raised without reading its body. The connection then stayed
        checked out until the exception was collected, so every failure opened
        a new socket, and `close()` could not release them. The errors are kept
        alive here on purpose, the way a batch script that collects them would.
        """
        errors: list[ResponseError] = []
        with HTTPClient(show_progress=True, retries=1) as client:
            for _ in range(3):
                with self.assertRaises(ResponseError) as caught:
                    client.get(f"{self.base_url}/missing")
                errors.append(caught.exception)

        self.assertEqual(len(self.peers), 1, "one TCP connection, reused")
        for error in errors:
            response = cast(Any, error.__cause__).response
            self.assertEqual(response.text, "{}", "the error body stays readable")

    def test_a_stream_the_caller_asked_for_is_left_unread_on_an_error(self) -> None:
        """Test the client does not read the error body of a stream the caller owns."""
        with (
            HTTPClient(show_progress=True, retries=1) as client,
            self.assertRaises(ResponseError) as caught,
        ):
            client.get(f"{self.base_url}/missing", stream=True)

        response = cast(Any, caught.exception.__cause__).response
        with response:
            self.assertFalse(response._content_consumed, "the client did not read it")
            self.assertEqual(response.content, b"{}")


#: Over `MIN_SIZE_FOR_PROGRESS` on purpose, so the progress path is fully live.
LARGE_BODY = b"snaffle!" * (6 * 1024 * 1024 // 8)


class _LargeBodyHandler(_QuietHandler):
    """Serves `LARGE_BODY` with a `Content-Length`, for any GET."""

    def do_GET(self) -> None:
        """Answers with the large body."""
        self.send_body(404 if self.path == "/missing" else 200, LARGE_BODY)


class TestProgressAgainstRealServer(_LocalServerTestCase):
    """The streaming opt-out, verified against a real socket.

    A `Session.request` mock cannot show this. The defect it guards was a body
    drained out from under a caller who asked to stream it, and only a real
    socket has a body to drain.
    """

    handler = _LargeBodyHandler

    def _remember(self, response: requests.Response, **_kwargs: Any) -> None:
        """Keep the response alive so garbage collection cannot hide a leak."""
        self.response = response
        self.addCleanup(response.close)

    def test_interrupted_download_closes_the_socket_before_the_client_exits(
        self,
    ) -> None:
        """Ctrl+C during setup or an update releases the unread response."""
        with HTTPClient(show_progress=True) as client:
            for stage in ("start", "update"):
                with self.subTest(stage=stage), patch("tqdm.tqdm") as bar:
                    if stage == "start":
                        bar.side_effect = KeyboardInterrupt
                    else:
                        bar.return_value.update.side_effect = KeyboardInterrupt
                    with self.assertRaises(KeyboardInterrupt):
                        client.get(self.base_url, hooks={"response": self._remember})
                    if stage == "update":
                        bar.return_value.close.assert_called_once()
                    self.assertTrue(self.response.raw.closed)

    def test_a_failed_verbose_write_closes_an_undelivered_stream(self) -> None:
        """The caller cannot close a stream if the response never reaches them."""
        with HTTPClient(verbose=True) as client:
            for path, status in (("/", 200), ("/missing", 404)):
                with self.subTest(path=path):
                    with (
                        patch("builtins.print", side_effect=[None, BrokenPipeError]),
                        self.assertRaises(BrokenPipeError),
                    ):
                        client.get(
                            self.base_url + path,
                            stream=True,
                            hooks={"response": self._remember},
                        )
                    self.assertEqual(self.response.status_code, status)
                    self.assertTrue(self.response.raw.closed)

    def test_explicit_stream_leaves_the_body_unread(self) -> None:
        """Test show_progress no longer drains a response asked to stream.

        Regression: the progress path ignored the caller's `stream=True` and
        consumed the body anyway, so the returned response had nothing left to
        iterate.

        `_content_consumed` is the assertion that separates the two cases.
        `iter_content` re-slices an already-buffered body, so it yields the full
        payload either way, so it cannot tell a live socket from a drained one.
        The flag is what the API reference documents, so it is the contract.
        The bar on stderr is the same difference, made visible.
        """
        stderr = io.StringIO()
        with HTTPClient(show_progress=True) as client:
            with contextlib.redirect_stderr(stderr):
                response = client.get(f"{self.base_url}/large", stream=True)

            self.assertFalse(cast(Any, response)._content_consumed)
            self.assertEqual(stderr.getvalue(), "", "no bar is drawn for a stream")
            self.assertEqual(b"".join(response.iter_content(65536)), LARGE_BODY)

    def test_progress_download_returns_a_read_response(self) -> None:
        """Test the buffering path still hands back a fully-read response."""
        stderr = io.StringIO()
        with HTTPClient(show_progress=True) as client:
            with contextlib.redirect_stderr(stderr):
                response = client.get(f"{self.base_url}/large")

            self.assertTrue(cast(Any, response)._content_consumed)
            self.assertIn("%", stderr.getvalue(), "a bar is drawn for a download")
            self.assertEqual(response.content, LARGE_BODY)


class _RecordingBar:
    """Stands in for `tqdm`, recording its total and how far it was advanced.

    The tests below check the contract with the bar, not the text tqdm draws,
    which depends on `TQDM_*` settings that tqdm reads when it is imported.
    """

    instances: ClassVar[list[_RecordingBar]] = []

    def __init__(self, total: int | None = None, **_: Any) -> None:
        self.total = total
        self.advanced = 0
        self.instances.append(self)

    def update(self, n: float | None = 1) -> bool | None:
        """Records a step."""
        self.advanced += int(n or 0)
        return True

    def close(self) -> None:
        """Does nothing; there is no terminal to give back."""


#: About 200 KB that will not compress, then 2 MB that compresses to almost nothing:
#: a few hundred KB on the wire that decode to 2.2 MB.
COMPRESSIBLE_BODY = random.Random(0).randbytes(200_000) + b"\0" * 2_000_000
GZIPPED_BODY = gzip.compress(COMPRESSIBLE_BODY, compresslevel=1)


class _GzipBodyHandler(_QuietHandler):
    """Serves gzip files with the compressed `Content-Length`."""

    def do_GET(self) -> None:
        """Answers with the gzip body."""
        body = GZIPPED_BODY
        if self.path == "/joined":
            body = gzip.compress(b"a" * 128) + gzip.compress(b"b" * 128)
        self.send_response(200)
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestProgressOnACompressedBody(_LocalServerTestCase):
    """The bar counts what crossed the wire, which is what `Content-Length` counts."""

    handler = _GzipBodyHandler

    def test_joined_gzip_members_are_read_once_each(self) -> None:
        """A streamed download must advance from one gzip member to the next."""
        with (
            HTTPClient() as client,
            client.get(f"{self.base_url}/joined", stream=True) as response,
        ):
            chunks = response.iter_content(chunk_size=128)
            self.assertEqual(next(chunks), b"a" * 128)
            self.assertEqual(next(chunks), b"b" * 128)
            self.assertIsNone(next(chunks, None))

    def test_the_bar_is_advanced_by_exactly_its_total(self) -> None:
        """Test a compressed download does not run the bar past its total.

        Regression: the bar's total is the `Content-Length`, which counts the
        compressed bytes on the wire, but it was advanced by the decoded chunks,
        so this body moved a bar of about 209 kB by 2.2 MB.
        """
        _RecordingBar.instances.clear()
        with (
            patch.object(HTTPClient, "MIN_SIZE_FOR_PROGRESS", 1024),
            patch("tqdm.tqdm", _RecordingBar),
            HTTPClient(show_progress=True) as client,
        ):
            response = client.get(f"{self.base_url}/")

        self.assertEqual(response.content, COMPRESSIBLE_BODY, "the body is decoded")
        (bar,) = _RecordingBar.instances
        self.assertEqual(bar.total, len(GZIPPED_BODY))
        self.assertEqual(bar.advanced, bar.total)


CHUNKED_BODY = b"snaffle!" * 40_000


class _ChunkedWithLengthHandler(_QuietHandler):
    """Sends a chunked body that also carries a `Content-Length` for the same bytes.

    RFC 9112 forbids the pair, but servers send it, and urllib3 reads the body as
    chunked without ever advancing `raw.tell()`.
    """

    def do_GET(self) -> None:
        """Answers with 320,000 bytes in 64,000-byte chunks."""
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Content-Length", str(len(CHUNKED_BODY)))
        self.end_headers()
        for start in range(0, len(CHUNKED_BODY), 64_000):
            chunk = CHUNKED_BODY[start : start + 64_000]
            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
        self.wfile.write(b"0\r\n\r\n")


class TestProgressOnAChunkedBody(_LocalServerTestCase):
    """The bar still moves when the transport cannot say how far the wire has got."""

    handler = _ChunkedWithLengthHandler

    def test_the_bar_falls_back_to_decoded_bytes(self) -> None:
        """Test a body whose `raw.tell()` never moves still fills the bar.

        Regression for the wire-byte counting: `raw.tell()` stays at zero for a
        chunked body, so trusting it froze the bar at 0%. The same happens for a
        response served by a caching session.
        """
        _RecordingBar.instances.clear()
        with (
            patch.object(HTTPClient, "MIN_SIZE_FOR_PROGRESS", 1024),
            patch("tqdm.tqdm", _RecordingBar),
            HTTPClient(show_progress=True) as client,
        ):
            response = client.get(f"{self.base_url}/")

        self.assertEqual(response.content, CHUNKED_BODY)
        (bar,) = _RecordingBar.instances
        self.assertEqual(bar.total, len(CHUNKED_BODY))
        self.assertEqual(bar.advanced, bar.total)


class _StalledBodyHandler(_QuietHandler):
    """Sends a 200 whose body stops after three of a hundred bytes, and holds on."""

    hits: ClassVar[list[str]] = []
    release: ClassVar[threading.Event] = threading.Event()

    def _stall(self) -> None:
        """Records the request, sends the headers and a fragment, then waits."""
        self.hits.append(self.command)
        self.send_response(200)
        self.send_header("Content-Length", "100")
        self.end_headers()
        self.wfile.write(b"abc")
        self.wfile.flush()
        self.release.wait(10)

    do_GET = _stall
    do_POST = _stall


class TestReadTimeoutMidBody(_LocalServerTestCase):
    """A read timeout after the headers maps differently from one before them.

    `TestRetryWithoutASocket.test_a_read_timeout_maps_by_method` covers a server
    that never answers. This is the common hang, a download that stops.
    """

    handler = _StalledBodyHandler

    @classmethod
    @override
    def tearDownClass(cls) -> None:
        """Lets the handler threads go before the server is closed."""
        _StalledBodyHandler.release.set()
        super().tearDownClass()

    def test_a_stalled_body_is_a_connection_error_and_is_not_retried(self) -> None:
        """Test `GET` and `POST` both end as `HTTPConnectionError`, after one try.

        `requests` raises `ConnectionError` when the body read times out, which
        is a connection error whatever the method, and the retry policy is out
        of reach once the response has started. Neither the `POST` landing in
        `HTTPClientError` nor the `GET` being replayed is what happens.
        """
        for verb in ("get", "post"):
            with self.subTest(verb=verb):
                _StalledBodyHandler.hits.clear()
                with (
                    HTTPClient(timeout=1, retries=3) as client,
                    self.assertRaises(HTTPConnectionError),
                ):
                    getattr(client, verb)(f"{self.base_url}/")

                self.assertEqual(_StalledBodyHandler.hits, [verb.upper()])


class _RetryAfterHandler(_QuietHandler):
    """Answers every GET with a 503 that asks the client to wait 99,999 seconds."""

    def do_GET(self) -> None:
        """Sends the 503 with a huge `Retry-After`."""
        self.send_response(503)
        self.send_header("Retry-After", "99999")
        self.send_header("Content-Length", "0")
        self.end_headers()


class TestRetryAfterIsCapped(_LocalServerTestCase):
    """A server cannot park the client for hours by asking it to wait."""

    handler = _RetryAfterHandler

    def test_a_huge_retry_after_is_capped_at_two_minutes(self) -> None:
        """Test the client sleeps at most 120 seconds between attempts.

        Regression: urllib3's own ceiling is six hours per retry, so a server
        answering 503 with `Retry-After: 99999` held a client with the default
        three attempts for twelve hours, and neither `timeout` nor `-v` showed
        it. Sleeping is patched out; what is checked is how long it was asked to.
        """
        sleeps: list[float] = []
        with (
            patch("urllib3.util.retry.time.sleep", side_effect=sleeps.append),
            HTTPClient(retries=3) as client,
            self.assertRaises(ResponseError),
        ):
            client.get(f"{self.base_url}/")

        self.assertEqual(sleeps, [120, 120])


class _OversizedChunkLineHandler(_QuietHandler):
    """Answers with a chunked body whose size line is padded past 64 KiB."""

    def do_GET(self) -> None:
        """Sends one valid five-byte chunk, its size written with 70,000 zeros."""
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.write(b"0" * 70_000 + b"5\r\nhello\r\n0\r\n\r\n")


class TestHostileResponses(_LocalServerTestCase):
    """What a server that misbehaves on purpose can and cannot do to a client."""

    handler = _OversizedChunkLineHandler

    def test_an_oversized_chunk_size_line_is_refused(self) -> None:
        """Test a chunk-size line over 64 KiB fails fast instead of being buffered.

        Regression for urllib3 < 2.8.0, which buffered a chunk-size line of any
        length, so one response could exhaust the client's memory. The body
        here is well-formed apart from the padding, so an unpatched urllib3
        returns `b"hello"` and this test fails.
        """
        with (
            HTTPClient(retries=1) as client,
            self.assertRaises(HTTPClientError) as caught,
        ):
            client.get(f"{self.base_url}/")

        self.assertIn("chunk size line", str(caught.exception))


class _EchoAcceptEncodingHandler(_QuietHandler):
    """Answers with the `Accept-Encoding` header the request carried."""

    def do_GET(self) -> None:
        """Sends the header's value back as the body."""
        self.send_body(200, self.headers.get("Accept-Encoding", "").encode())


@unittest.skipUnless(
    importlib.util.find_spec("brotli") is not None,
    "the speedups extra is not installed",
)
class TestSpeedupsExtra(_LocalServerTestCase):
    """The `speedups` extra must switch on every encoding it promises."""

    handler = _EchoAcceptEncodingHandler

    def test_the_extra_negotiates_brotli_and_zstd(self) -> None:
        """Test a client with the extra installed asks for `br` and `zstd`.

        Regression: the extra once named `zstandard`, which urllib3 stopped
        loading in 2.6.0, so zstd was silently never negotiated before
        Python 3.14. Only a request on the wire shows what the client offers.
        """
        with HTTPClient(retries=1) as client:
            offered = client.get(f"{self.base_url}/").text

        encodings = {token.strip() for token in offered.split(",")}
        self.assertLessEqual({"br", "zstd"}, encodings, offered)


class _RequestLineRecorder(socketserver.StreamRequestHandler):
    """Records the raw request line, then answers with an empty 200.

    `http.server` rewrites a request target that starts with `//` before a
    handler sees it, so only a raw socket shows what the client put on the wire.
    """

    lines: ClassVar[list[str]] = []

    @override
    def handle(self) -> None:
        """Reads the request line and closes the exchange."""
        self.lines.append(self.rfile.readline().decode("ascii").rstrip("\r\n"))
        self.wfile.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )


class TestRequestTarget(unittest.TestCase):
    """What the client writes on the request line."""

    def test_duplicate_leading_slashes_are_sent_as_written(self) -> None:
        """Collapsing a leading `//` changes the path of a presigned URL."""
        _RequestLineRecorder.lines.clear()
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _RequestLineRecorder)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with HTTPClient(retries=1) as client:
            client.get(f"http://127.0.0.1:{server.server_address[1]}//double//slash")

        self.assertEqual(_RequestLineRecorder.lines, ["GET //double//slash HTTP/1.1"])


class _RedirectToBadHostHandler(_QuietHandler):
    """Redirects every GET to a host that cannot be parsed."""

    def do_GET(self) -> None:
        """Answers with a 302 whose `Location` names `a..b`."""
        self.send_response(302)
        self.send_header("Location", "http://a..b/")
        self.send_header("Content-Length", "0")
        self.end_headers()


class TestServerChosenLocation(_LocalServerTestCase):
    """A redirect target is chosen by the server, so its errors are the client's."""

    handler = _RedirectToBadHostHandler

    def test_a_redirect_to_an_unparsable_host_is_a_client_error(self) -> None:
        """Test the failure is reported as `HTTPClientError`, not a raw urllib3 one."""
        with (
            HTTPClient(retries=1) as client,
            self.assertRaises(HTTPClientError) as caught,
        ):
            client.get(f"{self.base_url}/")

        self.assertIsInstance(caught.exception.__cause__, LocationParseError)


#: Past the largest float, but short enough for `int()` to accept.
HUGE_NUMBER = "9" * 400
#: Big enough that a fault in the middle comes after some of it has decoded.
GZIPPED_NOISE = gzip.compress(random.Random(0).randbytes(60_000))
#: Replies that `requests` or urllib3 fails to parse, as status, headers and body.
MALFORMED_REPLIES: dict[str, tuple[int, dict[str, str], bytes]] = {
    "/port": (302, {"Location": "http://127.0.0.1:abc/"}, b""),
    "/ipv6": (302, {"Location": "http://[::1/"}, b""),
    "/bytes": (302, {"Location": "/\xff\xfe"}, b""),
    "/retry-digits": (503, {"Retry-After": "9" * 5000}, b""),
    "/retry-date": (
        503,
        {"Retry-After": f"Mon, {HUGE_NUMBER} Jan 2024 00:00:00 GMT"},
        b"",
    ),
    "/corrupt-redirect": (
        302,
        {"Location": "/", "Content-Encoding": "gzip"},
        GZIPPED_NOISE[:30_000] + b"\xff" * 3_000 + GZIPPED_NOISE[33_000:],
    ),
    "/short-redirect": (
        302,
        {"Location": "/", "Content-Encoding": "gzip", "Content-Length": "50"},
        b"not gzip",
    ),
    "/brotli-redirect": (
        302,
        {"Location": "/", "Content-Encoding": "br"},
        b"\xff" * 5_000,
    ),
    "/digest": (401, {"WWW-Authenticate": 'Digest nonce="b"'}, b""),
    "/length": (200, {"Content-Length": HUGE_NUMBER}, b"abc"),
}


class _MalformedReplyHandler(_QuietHandler):
    """Records each request and sends the entry of `MALFORMED_REPLIES` for its path."""

    hits: ClassVar[list[str]] = []

    def _reply(self) -> None:
        """Reads the request body, then sends the reply and hangs up."""
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.hits.append(f"{self.command} {self.path}")
        status, headers, body = MALFORMED_REPLIES.get(self.path, (200, {}, b""))
        self.send_response(status)
        for name, value in ({"Content-Length": str(len(body))} | headers).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    do_GET = _reply
    do_POST = _reply


class TestMalformedReplies(_LocalServerTestCase):
    """A reply that cannot be parsed is a failed request, not a bad argument.

    `ValueError` tells the caller that nothing was sent. These replies arrive
    after the server had the request.
    """

    handler = _MalformedReplyHandler

    @override
    def setUp(self) -> None:
        """Forgets the requests of the previous test."""
        _MalformedReplyHandler.hits.clear()

    def test_a_malformed_reply_is_a_client_error(self) -> None:
        """Test errors that `requests` does not wrap leave as `HTTPClientError`.

        The port needs `auth`, because requests reads it only to decide whether
        to keep the credentials. `Retry-After` needs a second attempt to be read.
        """
        basic = ("user", "synthetic")
        cases: list[tuple[str, type[Exception], Any]] = [
            ("/port", ValueError, basic),
            ("/ipv6", ValueError, None),
            ("/bytes", UnicodeDecodeError, None),
            ("/retry-digits", ValueError, None),
            ("/retry-date", OverflowError, None),
            ("/corrupt-redirect", RuntimeError, None),
            ("/short-redirect", ProtocolError, None),
            ("/digest", KeyError, HTTPDigestAuth(*basic)),
        ]
        for path, cause, auth in cases:
            with self.subTest(path=path):
                _MalformedReplyHandler.hits.clear()
                with (
                    HTTPClient(timeout=5, retries=2) as client,
                    self.assertRaises(HTTPClientError) as caught,
                ):
                    client.get(self.base_url + path, auth=auth)

                self.assertIsInstance(caught.exception.__cause__, cause)
                self.assertEqual(_MalformedReplyHandler.hits, [f"GET {path}"])

    def test_a_broken_brotli_redirect_is_a_client_error(self) -> None:
        """Test the decoder's own error, which derives straight from `Exception`."""
        if importlib.util.find_spec("brotli") is None:
            self.skipTest("the speedups extra is not installed")
        with (
            HTTPClient(timeout=5) as client,
            self.assertRaises(HTTPClientError) as caught,
        ):
            client.post(f"{self.base_url}/brotli-redirect", data=b"x")

        self.assertRegex(str(caught.exception), "brotli")
        self.assertEqual(_MalformedReplyHandler.hits, ["POST /brotli-redirect"])

    def test_json_nested_too_deeply_keeps_its_own_error(self) -> None:
        """Test a `json=` argument the encoder cannot hold is not a failed request.

        The depth that exhausts the encoder depends on the platform's stack, so
        the transport raises the error.
        """
        failure = RecursionError("maximum recursion depth exceeded")
        adapter = _RecordingAdapter(failure=failure)
        with (
            HTTPClient(session=_session_over(adapter)) as client,
            self.assertRaises(RecursionError) as caught,
        ):
            client.post("http://h.test/", json=[])

        self.assertIs(caught.exception, failure)

    def test_a_write_the_server_received_is_not_a_value_error(self) -> None:
        """Test a `POST` is sent once and its bad redirect is logged and wrapped."""
        stdout = io.StringIO()
        with (
            contextlib.redirect_stdout(stdout),
            HTTPClient(timeout=5, verbose=True) as client,
            self.assertRaisesRegex(HTTPClientError, "Request failed: Invalid IPv6"),
        ):
            client.post(f"{self.base_url}/ipv6", data=b"x")

        self.assertEqual(_MalformedReplyHandler.hits, ["POST /ipv6"])
        self.assertIn("[VERBOSE] RequestException: Invalid IPv6", stdout.getvalue())

    def test_an_absurd_length_draws_no_bar(self) -> None:
        """Test a length no buffer can hold does not reach `tqdm`.

        tqdm converts it to a float, which overflows and leaves its lock held.
        The body is still short of the length, so the request fails.
        """
        with (
            contextlib.redirect_stderr(io.StringIO()),
            HTTPClient(timeout=5, show_progress=True) as client,
            self.assertRaises(HTTPClientError),
        ):
            client.get(f"{self.base_url}/length")

        self.assertEqual(_MalformedReplyHandler.hits, ["GET /length"])

    def test_an_error_from_the_callers_upload_is_wrapped(self) -> None:
        """Test a generator's own `ValueError` is kept as the cause.

        Part of the upload may have been sent, so it must not look like an
        argument the client refused.
        """
        failure = ValueError("bad record")

        def chunks() -> Iterator[bytes]:
            yield b"first"
            raise failure

        with (
            HTTPClient(timeout=5) as client,
            self.assertRaises(HTTPClientError) as caught,
        ):
            client.post(f"{self.base_url}/", data=chunks())

        self.assertIs(caught.exception.__cause__, failure)

    def test_a_failed_verbose_write_is_not_a_failed_request(self) -> None:
        """Test a closed stdout after a good reply keeps its own `ValueError`."""
        closed = ValueError("I/O operation on closed file")
        with (
            HTTPClient(timeout=5, verbose=True) as client,
            patch("builtins.print", side_effect=[None, closed, None]),
            self.assertRaises(ValueError) as caught,
        ):
            client.get(f"{self.base_url}/")

        self.assertIs(caught.exception, closed)
        self.assertEqual(_MalformedReplyHandler.hits, ["GET /"])


class _TruncatedErrorHandler(_QuietHandler):
    """Answers 500 and promises 100 bytes, sends ten, then hangs up."""

    def do_GET(self) -> None:
        """Sends a short error body and closes the connection."""
        self.send_response(500)
        self.send_header("Content-Length", "100")
        self.end_headers()
        self.wfile.write(b"0123456789")
        self.close_connection = True


class TestErrorBodyDrain(_LocalServerTestCase):
    """Reading a streamed error body must never change what the caller is told."""

    handler = _TruncatedErrorHandler

    def test_a_truncated_error_body_still_reports_the_status(self) -> None:
        """Test the HTTP status wins when the error body cannot be read.

        The client reads a streamed error body so the connection can be reused.
        When that read fails, the caller must still get the `ResponseError` with
        the real status, as they did before the read existed, not a transport
        error that hides it.
        """
        with (
            HTTPClient(show_progress=True, retries=1) as client,
            self.assertRaises(ResponseError) as caught,
        ):
            client.get(f"{self.base_url}/")

        response = cast(Any, caught.exception.__cause__).response
        self.assertEqual(response.status_code, 500)


class TestMalformedHosts(unittest.TestCase):
    """Hosts urllib3 refuses to parse are the caller's mistake, not an outage."""

    def test_an_unparsable_host_is_a_client_error(self) -> None:
        """Test a host urllib3 cannot encode raises `HTTPClientError`.

        Regression: urllib3 raises `LocationParseError` while connecting for an
        empty label (`a..b`) or a label over 63 characters, and it is not a
        `requests` exception, so it left `make_request` unwrapped. The API
        reference promises `HTTPClientError` for a malformed URL. Nothing is sent:
        the failure comes before any lookup.
        """
        for host in ("a..b", "a" * 300 + ".com"):
            with self.subTest(host=host[:20]):
                with (
                    HTTPClient(retries=1) as client,
                    self.assertRaises(HTTPClientError) as caught,
                ):
                    client.get(f"http://{host}/")

                self.assertNotIsInstance(caught.exception, HTTPConnectionError)
                self.assertIsInstance(caught.exception.__cause__, LocationParseError)

    def test_a_host_with_a_space_is_a_client_error(self) -> None:
        """Test a raw space in the host is rejected before any connection attempt.

        urllib3 < 2.8.0 accepted it and looked the mangled name up, so the
        failure surfaced as an `HTTPConnectionError` after a DNS round trip.
        """
        with (
            HTTPClient(retries=1) as client,
            self.assertRaises(HTTPClientError) as caught,
        ):
            client.get("http://exa mple.com/")

        self.assertNotIsInstance(caught.exception, HTTPConnectionError)


if __name__ == "__main__":
    unittest.main()
