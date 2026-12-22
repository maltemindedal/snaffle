"""Test cases for the package entry point."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from tests._isolation import setUpModule  # noqa: F401
from typing_extensions import override

from snaffle.__main__ import run

CLI_MAIN = "snaffle.__main__.main"


class TestRun(unittest.TestCase):
    """Test cases for `run`, the console script and `python -m` entry point."""

    @patch(CLI_MAIN)
    def test_run_delegates_to_the_cli(self, mock_main: MagicMock) -> None:
        """Test the entry point calls the CLI and exits with the code it returns."""
        mock_main.return_value = 0

        with (
            patch("sys.stdout", new=io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            run()

        mock_main.assert_called_once_with()
        self.assertEqual(caught.exception.code, 0)

    @patch(CLI_MAIN)
    def test_run_exits_with_the_cli_error_code(self, mock_main: MagicMock) -> None:
        """Test a non-zero code from the CLI reaches the process exit status."""
        mock_main.return_value = 1

        with (
            patch("sys.stdout", new=io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            run()

        self.assertEqual(caught.exception.code, 1)

    @patch(CLI_MAIN, side_effect=KeyboardInterrupt)
    def test_keyboard_interrupt_exits_zero(self, _: MagicMock) -> None:
        """Test Ctrl+C is a clean exit, not a traceback.

        The console script points at `run` rather than `cli:main` precisely so
        that it gets this handling; see the CLI reference on exit codes.
        """
        with (
            patch("sys.stdout", new=io.StringIO()) as fake_stdout,
            self.assertRaises(SystemExit) as caught,
        ):
            run()

        self.assertEqual(caught.exception.code, 0)
        self.assertIn("Operation cancelled by user", fake_stdout.getvalue())

    @patch(CLI_MAIN, side_effect=ValueError("boom"))
    def test_other_exceptions_are_not_swallowed(self, _: MagicMock) -> None:
        """Test only KeyboardInterrupt is special-cased."""
        with patch("sys.stdout", new=io.StringIO()), self.assertRaises(ValueError):
            run()


@unittest.skipIf(sys.platform == "win32", "relies on POSIX pipe semantics")
class TestBrokenPipe(unittest.TestCase):
    """A reader that exits early, as in `snaffle GET url | head`, is not an error to report."""

    #: Runs `run()` with a `main` that writes `sys.argv[1]` bytes to stdout.
    PROBE = (
        "import sys\n"
        "from unittest.mock import patch\n"
        "from snaffle import __main__\n"
        "def fake_main():\n"
        "    sys.stdout.write('x' * int(sys.argv[1]))\n"
        "    return 0\n"
        "with patch.object(__main__, 'main', fake_main):\n"
        "    __main__.run()\n"
    )

    def _run_into_a_closed_pipe(self, size: int) -> subprocess.CompletedProcess[str]:
        """Runs the probe with stdout on a pipe whose reader has already gone."""
        read_end, write_end = os.pipe()
        os.close(read_end)
        # Unbuffered output would fail inside `main`, not at the final flush.
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        try:
            return subprocess.run(
                [sys.executable, "-c", self.PROBE, str(size)],
                stdout=write_end,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
        finally:
            os.close(write_end)

    def test_a_closed_pipe_exits_one_without_a_traceback(self) -> None:
        """Test neither a large nor a small write leaves noise behind.

        Regression: a large body raised `BrokenPipeError` with a 13-line
        traceback, and a small one, still buffered when `main` returned, failed at
        interpreter shutdown with `Exception ignored ...` and exit status 120.
        """
        for size in (300_000, 100):
            with self.subTest(size=size):
                result = self._run_into_a_closed_pipe(size)

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stderr, "", "nothing may reach stderr")


class TestUnusualStdout(unittest.TestCase):
    """`run` must not depend on there being an ordinary stdout."""

    @patch(CLI_MAIN, return_value=0)
    def test_a_stdout_that_is_missing_or_cannot_flush_is_fine(
        self, _: MagicMock
    ) -> None:
        """Test a closed descriptor (`sys.stdout` is None) or a bare object exits 0.

        Regression: `run` flushed stdout to surface a closed pipe, which raised
        `AttributeError` here where the code before it exited normally.
        """
        for name, stdout in (("closed", None), ("no flush", object())):
            with (
                self.subTest(stdout=name),
                patch("sys.stdout", new=stdout),
                self.assertRaises(SystemExit) as caught,
            ):
                run()

            self.assertEqual(caught.exception.code, 0)

    @patch(CLI_MAIN, return_value=0)
    def test_a_stdout_that_refuses_to_be_reconfigured_is_fine(
        self, _: MagicMock
    ) -> None:
        """Test `reconfigure` failing with `OSError` or `ValueError` is not fatal.

        The escaping is a courtesy for output that could not be encoded; a stream
        that will not take it must not stop the command from running.
        """
        for error in (OSError("bad descriptor"), ValueError("closed file")):
            with (
                self.subTest(error=type(error).__name__),
                patch("sys.stdout", new=_Stubborn(error)),
                self.assertRaises(SystemExit) as caught,
            ):
                run()

            self.assertEqual(caught.exception.code, 0)

    @patch(CLI_MAIN, side_effect=BrokenPipeError)
    def test_a_broken_pipe_on_a_stream_without_a_descriptor_exits_one(
        self, _: MagicMock
    ) -> None:
        """Test redirecting stdout to devnull is skipped when there is no descriptor."""
        with (
            patch("sys.stdout", new=io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            run()

        self.assertEqual(caught.exception.code, 1)

    @unittest.skipIf(sys.platform == "win32", "relies on POSIX file descriptors")
    def test_help_with_stdout_closed_exits_zero(self) -> None:
        """Test the real entry point with file descriptor 1 closed, as under pythonw."""
        result = subprocess.run(
            ["sh", "-c", 'exec "$0" "$@" >&-', sys.executable, "-m", "snaffle", "HELP"],
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class _Stubborn:
    """A stdout on the default error handler that will not be reconfigured."""

    errors = "strict"

    def __init__(self, error: Exception) -> None:
        self._error = error

    def reconfigure(self, **_kwargs: Any) -> None:
        """Refuses, as a stream does that is closed or has no buffer to swap."""
        raise self._error

    def flush(self) -> None:
        """Has nothing to flush."""


def _run_cli(method: str, url: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Use the console script from the interpreter running the suite."""
    script = Path(sys.executable).with_name(
        "snaffle.exe" if os.name == "nt" else "snaffle"
    )
    return subprocess.run(
        [str(script), method, url, *args],
        env={**os.environ, "NETRC": os.devnull, "NO_PROXY": "127.0.0.1"},
        capture_output=True,
        text=True,
        timeout=15,
    )


class _QuietHandler(BaseHTTPRequestHandler):
    """Keep request logging out of console tests."""

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Discard the server's access log."""


class _ConsoleTestCase(unittest.TestCase):
    """Run a local endpoint for the installed console script."""

    def _listen(self, handler: type[BaseHTTPRequestHandler]) -> int:
        """Keep a loopback server alive for the test and return its port."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port


class TestRedirects(_ConsoleTestCase):
    """Observe headers and attempts at two origins on distinct loopback ports."""

    def test_api_key_stays_at_the_first_origin(self) -> None:
        """A same-origin hop keeps the key. A cross-origin hop and retry lose it."""
        visits: list[tuple[int, str, str | None, str | None, str | None]] = []

        class Handler(_QuietHandler):
            def do_GET(self) -> None:
                """Redirect twice, then ask for one retry at the destination."""
                visits.append(
                    (
                        self.connection.getsockname()[1],
                        self.path,
                        self.headers.get("X-Api-Key"),
                        self.headers.get("Authorization"),
                        self.headers.get("X-Trace"),
                    )
                )
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header("Location", "/next")
                elif self.path == "/next":
                    self.send_response(307)
                    self.send_header("Location", f"http://127.0.0.1:{second}/end")
                else:
                    self.send_response(503 if len(visits) == 3 else 200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        first, second = self._listen(Handler), self._listen(Handler)
        result = _run_cli(
            "GET",
            f"http://127.0.0.1:{first}/start",
            "-v",
            "-H",
            "X-API-KEY: test-key",
            "-H",
            "Authorization: Bearer test-token",
            "-H",
            "X-Trace: trace",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            visits,
            [
                (first, "/start", "test-key", "Bearer test-token", "trace"),
                (first, "/next", "test-key", "Bearer test-token", "trace"),
                (second, "/end", None, None, "trace"),
                (second, "/end", None, None, "trace"),
            ],
        )
        self.assertNotIn("test-key", result.stdout + result.stderr)
        self.assertNotIn("test-token", result.stdout + result.stderr)
        self.assertIn("'X-API-KEY': '<redacted>'", result.stdout)
        self.assertIn("Status Code: 200", result.stdout)

    def test_no_redirects_stops_before_a_second_post(self) -> None:
        """A 307 must not send the POST body to a second path."""
        writes: list[tuple[str, bytes]] = []

        class Handler(_QuietHandler):
            def do_POST(self) -> None:
                """Offer to send the same write again."""
                writes.append(
                    (self.path, self.rfile.read(int(self.headers["Content-Length"])))
                )
                if self.path == "/start":
                    self.send_response(307)
                    self.send_header("Location", "/next")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        port = self._listen(Handler)
        result = _run_cli(
            "POST",
            f"http://127.0.0.1:{port}/start",
            "-d",
            "null",
            "--no-redirects",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(writes, [("/start", b"null")])
        self.assertIn("Status Code: 307", result.stdout)
        self.assertIn("Location: /next", result.stdout)


class TestHeaderInput(_ConsoleTestCase):
    """Check that the installed CLI rejects bad headers before a write."""

    def test_invalid_headers_never_send_or_echo_the_value(self) -> None:
        """Even verbose mode must keep the rejected value out of diagnostics."""
        visits: list[tuple[str | None, str | None]] = []

        class Handler(_QuietHandler):
            def do_POST(self) -> None:
                """Record the headers of every write."""
                visits.append(
                    (self.headers.get("X-Trace"), self.headers.get("X-Empty"))
                )
                self.send_response(204)
                self.end_headers()

        url = f"http://127.0.0.1:{self._listen(Handler)}/"
        for header in ("Bad Name: test-secret", "Authorization: test-secret\nmore"):
            with self.subTest(header=header):
                visits.clear()
                result = _run_cli("POST", url, "-v", "-H", header)
                self.assertEqual(visits, [])
                self.assertNotIn("test-secret", result.stdout + result.stderr)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Invalid header", result.stdout)
                self.assertEqual(result.stderr, "")

        result = _run_cli("POST", url, "-H", "X-Trace: a:b", "-H", "X-Empty:")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(visits, [("a:b", "")])


class TestJSONInput(_ConsoleTestCase):
    """Check the bytes a server receives from the installed console script."""

    @override
    def setUp(self) -> None:
        """Record every write, including any made after a parse error."""
        self.received: list[tuple[str, bytes, list[str]]] = []
        received = self.received

        class Handler(_QuietHandler):
            def do_POST(self) -> None:
                """Record the method, body and all content type headers."""
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                received.append(
                    (self.command, body, self.headers.get_all("Content-Type", []))
                )
                self.send_response(204)
                self.end_headers()

            do_PUT = do_POST
            do_PATCH = do_POST

        self.url = f"http://127.0.0.1:{self._listen(Handler)}/"

    def test_json_values_and_omitted_bodies(self) -> None:
        """Only an omitted or empty argument should leave the body empty."""
        json_type = ["application/json"]
        for method, args, body, types in (
            ("POST", (), b"", []),
            ("POST", ("-d", ""), b"", []),
            ("POST", ("-d", "null"), b"null", json_type),
            ("PUT", ("--data", " null "), b" null ", json_type),
            (
                "PATCH",
                ("-d", "null", "-H", "content-type: application/merge-patch+json"),
                b"null",
                ["application/merge-patch+json"],
            ),
            ("POST", ("-d", '"null"'), b'"null"', json_type),
            ("POST", ("-d", "false"), b"false", json_type),
            ("POST", ("-d", "0"), b"0", json_type),
            ("POST", ("-d", '{"x":1}'), b'{"x":1}', json_type),
        ):
            with self.subTest(method=method, args=args):
                self.received.clear()
                result = _run_cli(method, self.url, *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.received, [(method, body, types)])

    def test_json_text_arrives_as_typed(self) -> None:
        """Parsing and encoding the text again would change each of these."""
        for text in (
            '{"price": 1.10}',
            "[1E5,-0,1e2,0.1000000000000000055]",
            '{"a":1,"a":2}',
            '{"a":"\u00e9\u2192\U0001f600"}',
            r'["\/", "\u00e9", "\ud800"]',
            ' {\r\n\t"a" :1 }\n',
            # Valid JSON that Python cannot hold as a number.
            '{"a": 1e400}',
            "9" * 4301,
        ):
            with self.subTest(text=text[:40]):
                self.received.clear()
                result = _run_cli("POST", self.url, "-d", text)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(
                    self.received, [("POST", text.encode(), ["application/json"])]
                )

    def test_data_that_is_not_utf_8_never_sends_a_request(self) -> None:
        """Python hands each undecodable byte to the CLI as a lone surrogate."""
        for value in ('{"key": "test-secret\udcff"}', '{"key": "test-secret"}\udcff'):
            with self.subTest(value=ascii(value)):
                self.received.clear()
                result = _run_cli("POST", self.url, "-v", "-d", value)
                self.assertEqual(self.received, [])
                self.assertEqual(result.returncode, 1)
                self.assertEqual(
                    result.stdout, "Error: JSON data is not valid UTF-8.\n"
                )
                self.assertEqual(result.stderr, "")

    def test_bad_json_never_sends_a_request(self) -> None:
        """Invalid input should give a clean CLI error."""
        for value in ("{bad", "   ", "NaN", '{"a": Infinity}', "[-Infinity]"):
            with self.subTest(value=value):
                result = _run_cli("POST", self.url, "-d", value)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.received, [])
                self.assertIn("Invalid JSON data", result.stdout)
                self.assertEqual(result.stderr, "")

    def test_oversized_timeout_never_sends_a_request(self) -> None:
        """A large integer must not produce a traceback or start a write."""
        result = _run_cli("POST", self.url, "-d", "null", "-t", "9223372037")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.received, [])
        self.assertEqual(result.stdout, "Error: timeout is too large\n")
        self.assertEqual(result.stderr, "")


class TestErrorResponses(_ConsoleTestCase):
    """A 4xx or 5xx reply is shown like any other, after the error line."""

    @override
    def setUp(self) -> None:
        """Serve one error reply per path."""
        replies = {
            "/json": (422, {"X-Reason": "name"}, b'{"detail":"name is required"}'),
            "/empty": (404, {}, b""),
            "/short": (500, {"Content-Length": "50"}, b"cut off"),
        }

        class Handler(_QuietHandler):
            def do_GET(self) -> None:
                """Send the reply for the path and hang up."""
                status, headers, body = replies[self.path]
                self.send_response(status)
                for name, value in (
                    {"Content-Length": str(len(body))} | headers
                ).items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                self.close_connection = True

            do_POST = do_GET
            do_HEAD = do_GET

        self.url = f"http://127.0.0.1:{self._listen(Handler)}"

    def test_the_reply_follows_the_error_line(self) -> None:
        """The server's explanation is in the body, so the CLI has to show it."""
        for method, args in (("POST", ()), ("GET", ("--progress",)), ("GET", ("-v",))):
            with self.subTest(method=method, args=args):
                result = _run_cli(method, f"{self.url}/json", *args)

                self.assertEqual((result.returncode, result.stderr), (1, ""))
                error, _, reply = result.stdout.partition("\n\nStatus Code: 422\n")
                self.assertIn("Error: HTTP error occurred: 422", error)
                self.assertIn("\nHeaders:\n", reply)
                self.assertIn("X-Reason: name\n", reply)
                self.assertTrue(
                    reply.endswith(
                        '\nResponse Body:\n{\n    "detail": "name is required"\n}\n'
                    ),
                    reply,
                )

    def test_an_error_without_a_body_shows_status_and_headers(self) -> None:
        """An empty body, or the reply to `HEAD`, leaves out the body section."""
        for method, path in (("GET", "/empty"), ("HEAD", "/json")):
            with self.subTest(method=method):
                result = _run_cli(method, self.url + path)

                self.assertEqual((result.returncode, result.stderr), (1, ""))
                self.assertIn("\nHeaders:\n", result.stdout)
                self.assertNotIn("Response Body:", result.stdout)

    def test_a_body_that_breaks_off_still_shows_the_status(self) -> None:
        """With `--progress` the status arrives before the body fails to."""
        result = _run_cli("GET", f"{self.url}/short", "--progress")

        self.assertEqual((result.returncode, result.stderr), (1, ""))
        self.assertIn("Error: HTTP error occurred: 500", result.stdout)
        self.assertIn("\nStatus Code: 500\n", result.stdout)
        self.assertTrue(
            result.stdout.endswith("\nError: the response body could not be read\n")
        )


class _Utf8Handler(BaseHTTPRequestHandler):
    """Serves a UTF-8 text body that no ASCII stdout can represent."""

    protocol_version = "HTTP/1.1"

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Discards the per-request log line."""

    def do_GET(self) -> None:
        """Answers with `caf\u00e9 \u2192 \u65e5\u672c`."""
        body = "caf\u00e9 \u2192 \u65e5\u672c".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestStdoutEncoding(unittest.TestCase):
    """The response must survive a stdout that cannot encode all of it."""

    def _snaffle(
        self, *args: str, encoding: str = "ascii"
    ) -> subprocess.CompletedProcess[str]:
        """Runs the real entry point with a stdout of the given encoding.

        The child inherits `os.environ`, which `tests._isolation` has cleared of
        the machine's proxy settings: it talks to a server on the loopback
        interface, and through a proxy that request fails for reasons that are
        not under test.
        """
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
        env["PYTHONIOENCODING"] = encoding
        return subprocess.run(
            [sys.executable, "-m", "snaffle", *args],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_a_body_stdout_cannot_encode_is_shown_with_escapes(self) -> None:
        """Test the request that succeeded is not turned into an error.

        Regression: one character outside the stdout encoding raised
        `UnicodeEncodeError` while the whole response was being written, so
        nothing was printed and the exit code was 1, although the server had
        answered 200. This is the default on Windows for redirected output.
        """
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Utf8Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        result = self._snaffle("GET", f"http://127.0.0.1:{server.server_address[1]}/")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Status Code: 200", result.stdout)
        self.assertIn("caf\\xe9 \\u2192 \\u65e5\\u672c", result.stdout)

    def test_an_error_handler_the_user_chose_is_kept(self) -> None:
        """Test `PYTHONIOENCODING=ascii:<handler>` still does what it says.

        Only the default, `strict`, fails on such a character, so only that is
        replaced. `replace`, `ignore` and the rest never failed, and someone who
        asked for them gets them: escaping over them changed output that had
        been working.
        """
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Utf8Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/"

        for handler, shown in (
            ("replace", "caf? ? ??"),
            ("ignore", "caf  \n"),
            ("xmlcharrefreplace", "caf&#233; &#8594; &#26085;&#26412;"),
        ):
            with self.subTest(handler=handler):
                result = self._snaffle("GET", url, encoding=f"ascii:{handler}")

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(shown, result.stdout)
                self.assertNotIn("\\x", result.stdout)

    def test_an_error_naming_a_non_ascii_url_still_prints(self) -> None:
        """Test the `Error:` line survives a URL stdout cannot encode."""
        result = self._snaffle("GET", "http://127.0.0.1:9/caf\u00e9", "-t", "2")

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue(result.stdout.startswith("Error:"), result.stdout)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
