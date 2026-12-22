"""Test cases for the CLI module."""

from __future__ import annotations

import inspect
import io
import re
import subprocess
import sys
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import requests
from tests._isolation import setUpModule  # noqa: F401
from typing_extensions import override

from snaffle.cli import (
    _PROGRESS_THRESHOLD_MIB,
    COMMANDS,
    EXAMPLES,
    _indent_exceeds,
    _parse_headers,
    create_parser,
    main,
)
from snaffle.exceptions import HTTPClientError, ResponseError
from snaffle.http_client import HTTPClient

MAKE_REQUEST = "snaffle.http_client.HTTPClient.make_request"


class _Terminal(io.StringIO):
    """A stdout that reports being a terminal."""

    @override
    def isatty(self) -> bool:
        """Says this is a terminal."""
        return True


class TestCLI(unittest.TestCase):
    """Test cases for the CLI module."""

    @staticmethod
    def _build_response(
        status_code: int = 200,
        text: str = "",
        headers: dict[str, str] | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            status_code=status_code,
            text=text,
            headers=headers or {"content-type": "text/plain"},
        )

    def test_help_command(self) -> None:
        """Test the HELP command prints the usage examples and returns 0."""
        with patch("sys.stdout", new=io.StringIO()) as fake_stdout:
            exit_code = main(["HELP"])

        output = fake_stdout.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("Examples:", output)
        self.assertIn("Normal GET request:", output)
        self.assertIn(EXAMPLES, output)

    def test_no_command_prints_help(self) -> None:
        """Test a bare invocation falls back to the same help path."""
        with patch("sys.stdout", new=io.StringIO()) as fake_stdout:
            exit_code = main([])

        self.assertEqual(exit_code, 0)
        self.assertIn("Examples:", fake_stdout.getvalue())

    @patch(MAKE_REQUEST)
    def test_get_command(self, mock_request: MagicMock) -> None:
        """Test the GET command."""
        mock_request.return_value = self._build_response(text="Success")

        with patch("sys.stdout", new=io.StringIO()) as fake_stdout:
            exit_code = main(["GET", "https://api.example.com"])

        output = fake_stdout.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("Status Code: 200", output)
        self.assertIn("Headers:", output)
        self.assertIn("Response Body:", output)
        self.assertIn("Success", output)
        mock_request.assert_called_once_with("GET", "https://api.example.com")

    @patch(MAKE_REQUEST)
    def test_post_command(self, mock_request: MagicMock) -> None:
        """Test the POST command."""
        mock_request.return_value = self._build_response(
            status_code=201,
            text='{"created": true}',
            headers={"content-type": "application/json"},
        )

        with patch("sys.stdout", new=io.StringIO()) as fake_stdout:
            main(["POST", "https://api.example.com", "-d", '{"key": "value"}'])

        output = fake_stdout.getvalue()
        self.assertIn("Status Code: 201", output)
        self.assertIn('"created": true', output)
        mock_request.assert_called_once_with(
            "POST",
            "https://api.example.com",
            json={"key": "value"},
        )

    @patch(MAKE_REQUEST)
    def test_a_too_deeply_nested_json_body_is_printed_as_text(
        self, mock_request: MagicMock
    ) -> None:
        """Test a body the JSON parser cannot handle falls back to plain text.

        Regression: nesting deep enough to exhaust the parser raises
        `RecursionError`, which is not a `ValueError`, so the CLI died with a
        traceback and printed neither the status nor the body. The depth that
        triggers this error varies with the interpreter and platform.
        """
        body = "[[1]]"
        mock_request.return_value = self._build_response(
            text=body, headers={"content-type": "application/json"}
        )

        with (
            patch("snaffle.cli.json.loads", side_effect=RecursionError),
            patch("sys.stdout", new=io.StringIO()) as fake_stdout,
        ):
            exit_code = main(["GET", "https://api.example.com"])

        output = fake_stdout.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("Status Code: 200", output)
        self.assertIn(body, output)

    def _print_body(self, body: str) -> str:
        """Prints a JSON `body` through the CLI and returns what it wrote."""
        with patch(MAKE_REQUEST) as mock_request:
            mock_request.return_value = self._build_response(
                text=body, headers={"content-type": "application/json"}
            )
            with patch("sys.stdout", new=io.StringIO()) as fake_stdout:
                exit_code = main(["GET", "https://api.example.com"])

        self.assertEqual(exit_code, 0)
        return fake_stdout.getvalue()

    def test_a_body_nested_past_the_indent_budget_is_not_indented(self) -> None:
        """Test deep JSON is printed as received rather than pretty-printed.

        Regression: Python 3.13 and 3.14 parse this body, and `indent=4` then
        writes a line per level with four spaces of indent per level before it.
        That is about 100 MB for 5,000 levels and gigabytes for 20,000, which
        ran the CI runner out of memory. Python 3.10 to 3.12 refuse to print it,
        so the assertion holds on all of them.
        """
        body = "[" * 5_000 + "]" * 5_000

        output = self._print_body(body)

        self.assertIn(body, output)
        self.assertLess(len(output), 3 * len(body))

    def test_a_wide_body_that_is_also_deep_is_not_indented(self) -> None:
        """Test depth alone is not the limit: width multiplies it.

        Regression: a cap on the depth let through 990 levels holding 100,000
        scalars, a 202 KB body that printed as 400 MB, since every scalar line
        starts with as many as 3,960 spaces. This one is 41 KB and would print
        as 40 MB.
        """
        body = "[" * 500 + "1," * 20_000 + "1" + "]" * 500

        output = self._print_body(body)

        self.assertIn(body, output)
        self.assertLess(len(output), 3 * len(body))

    def test_ordinary_nested_json_is_still_indented(self) -> None:
        """Test a document of realistic shape is pretty-printed as before."""
        body = '{"a": {"b": [{"c": [1, 2, {"d": null}]}, "x"]}}'

        output = self._print_body(body)

        self.assertIn('{\n    "a": {\n        "b": [', output)
        self.assertNotIn(body, output)

    @patch(MAKE_REQUEST)
    def test_lowercase_alias_sends_the_uppercase_method(
        self, mock_request: MagicMock
    ) -> None:
        """Test `snaffle get` reaches the client as a normalized `GET`."""
        mock_request.return_value = self._build_response(text="Success")

        with patch("sys.stdout", new=io.StringIO()):
            main(["get", "https://api.example.com"])

        mock_request.assert_called_once_with("GET", "https://api.example.com")

    def test_progress_is_not_available_for_post(self) -> None:
        """Test --progress on POST is an argparse error, which still exits 2.

        argparse exits from inside `parse_args`, so this code never reaches
        `main`'s return value; see the CLI reference on exit codes.
        """
        with (
            self.assertRaises(SystemExit) as caught,
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            main(["POST", "https://api.example.com", "--progress"])

        self.assertEqual(caught.exception.code, 2)

    def test_invalid_header_value_returns_one(self) -> None:
        """Test invalid header formatting returns a CLI error."""
        fake_stdout = io.StringIO()
        with patch("sys.stdout", new=fake_stdout):
            exit_code = main(["GET", "https://api.example.com", "-H", "Authorization"])

        self.assertEqual(exit_code, 1)
        self.assertIn("Invalid header format", fake_stdout.getvalue())

    def test_header_names_and_values_keep_valid_characters(self) -> None:
        """Token punctuation, empty values and colons inside values are valid."""
        name = "X-!#$%&'*+.^_`|~09"
        self.assertEqual(
            _parse_headers([f" {name}\t: café\t: value ", "X-Empty:"]),
            {name: "café\t: value", "X-Empty": ""},
        )

    def test_malformed_headers_are_rejected_before_trimming_or_overwriting(
        self,
    ) -> None:
        """A later header must not hide an invalid earlier argument."""
        for header in (
            ": empty name",
            "Bad Name: space",
            "Bad/Name: separator",
            "Café: non-ASCII name",
            "X-Test\r: malformed",
            "X-Test: trailing newline\n",
            "X-Test: a\x00b",
            "X-Test: a\x7fb",
            "X-Test: \u2192",
        ):
            with (
                self.subTest(header=header),
                self.assertRaisesRegex(ValueError, "Invalid header"),
            ):
                _parse_headers([header, "X-Test: valid"])

    def test_invalid_json_value_returns_one(self) -> None:
        """Test invalid JSON data returns a CLI error."""
        fake_stdout = io.StringIO()
        with patch("sys.stdout", new=fake_stdout):
            exit_code = main(["POST", "https://api.example.com", "-d", "{not-json}"])

        self.assertEqual(exit_code, 1)
        self.assertIn("Invalid JSON data", fake_stdout.getvalue())

    @patch(MAKE_REQUEST)
    def test_json_too_deep_to_parse_is_rejected(self, request: MagicMock) -> None:
        """Exercise parser exhaustion independently of the host's stack size."""
        with (
            patch("snaffle.cli.json.loads", side_effect=RecursionError),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            code = main(["POST", "http://127.0.0.1:9/", "-d", "[[]]"])
        request.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn("nested too deeply", output.getvalue())

    def test_json_can_exceed_the_recursion_limit_during_encoding(self) -> None:
        """Encoding runs deeper in the call stack than the initial parse."""
        with (
            patch("requests.models.complexjson.dumps", side_effect=RecursionError),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            code = main(["POST", "http://127.0.0.1:9/", "-d", "[[]]"])
        self.assertEqual(code, 1)
        self.assertIn("nested too deeply", output.getvalue())

    def test_invalid_timeout_returns_one(self) -> None:
        """A non-positive integer is a CLI input error after argument parsing."""
        fake_stdout = io.StringIO()
        with patch("sys.stdout", new=fake_stdout):
            exit_code = main(["GET", "http://127.0.0.1:9/", "-t", "0"])

        self.assertEqual(exit_code, 1)
        self.assertIn("Error: timeout must be greater than 0", fake_stdout.getvalue())

    @patch(MAKE_REQUEST)
    def test_largest_whole_second_socket_timeout_is_accepted(
        self, request: MagicMock
    ) -> None:
        """The last whole second before the socket timeout overflows is valid."""
        request.return_value = self._build_response(text="")
        with patch("sys.stdout", new=io.StringIO()):
            code = main(["GET", "http://127.0.0.1:9/", "-t", "9223372036"])
        self.assertEqual(code, 0)
        request.assert_called_once()

    @patch(MAKE_REQUEST, side_effect=HTTPClientError("Connection error occurred"))
    def test_client_error_returns_one(self, _: MagicMock) -> None:
        """Test any HTTPClientError is reported and returns a CLI error."""
        fake_stdout = io.StringIO()
        with patch("sys.stdout", new=fake_stdout):
            exit_code = main(["GET", "https://api.example.com"])

        self.assertEqual(exit_code, 1)
        self.assertIn("Error: Connection error occurred", fake_stdout.getvalue())

    @patch(MAKE_REQUEST)
    def test_a_hostile_response_cannot_drive_a_terminal(
        self, mock_request: MagicMock
    ) -> None:
        """Test control characters from the server are escaped on a terminal.

        A server chooses the header values and a text body. On a terminal they
        could retitle the window, clear or rewrite the screen, or write the
        clipboard, so the raw escape is never written there.
        """
        mock_request.return_value = self._build_response(
            text="hello \x1b[2J\x1b]0;pwned\x07 world",
            headers={"content-type": "text/plain", "x-evil": "\x1b[31mred\r\x9b"},
        )

        with patch("sys.stdout", new=_Terminal()) as terminal:
            exit_code = main(["GET", "https://api.example.com"])

        output = terminal.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertNotIn("\x1b", output)
        self.assertNotIn("\x07", output)
        self.assertIn("x-evil: \\x1b[31mred\\x0d\\x9b", output)
        self.assertIn("hello \\x1b[2J\\x1b]0;pwned\\x07 world", output)

    @patch(MAKE_REQUEST)
    def test_the_same_response_is_written_untouched_when_piped(
        self, mock_request: MagicMock
    ) -> None:
        """Test output that is not a terminal keeps every byte the server sent."""
        mock_request.return_value = self._build_response(
            text="hello \x1b[2J world", headers={"x-evil": "\x1b[31mred"}
        )

        with patch("sys.stdout", new=io.StringIO()) as fake_stdout:
            main(["GET", "https://api.example.com"])

        self.assertIn("x-evil: \x1b[31mred", fake_stdout.getvalue())
        self.assertIn("hello \x1b[2J world", fake_stdout.getvalue())

    @patch(
        MAKE_REQUEST, side_effect=HTTPClientError("HTTP error occurred: 500 \x1b[2J")
    )
    def test_an_error_message_cannot_drive_a_terminal(self, _: MagicMock) -> None:
        """Test the `Error:` line, which carries the server's reason phrase, is safe."""
        with patch("sys.stdout", new=_Terminal()) as terminal:
            exit_code = main(["GET", "https://api.example.com"])

        self.assertEqual(exit_code, 1)
        self.assertNotIn("\x1b", terminal.getvalue())
        self.assertIn("500 \\x1b[2J", terminal.getvalue())

    @patch(MAKE_REQUEST)
    def test_an_error_reply_cannot_drive_a_terminal(
        self, mock_request: MagicMock
    ) -> None:
        """Test the headers and body of a 4xx reply are escaped too."""
        response = self._build_response(
            status_code=400, text="no \x1b[2J", headers={"x-evil": "\x1b[31mred"}
        )
        error = ResponseError("HTTP error occurred: 400")
        error.__cause__ = requests.HTTPError(response=cast(requests.Response, response))
        mock_request.side_effect = error

        with patch("sys.stdout", new=_Terminal()) as terminal:
            exit_code = main(["GET", "https://api.example.com"])

        self.assertEqual(exit_code, 1)
        self.assertNotIn("\x1b", terminal.getvalue())
        self.assertIn("x-evil: \\x1b[31mred", terminal.getvalue())
        self.assertIn("no \\x1b[2J", terminal.getvalue())

    def test_usage_line_is_stable_across_entry_points(self) -> None:
        """Test help output names the command, not whatever launched it."""
        # Python 3.14 styles argparse output on a colour terminal, which puts an
        # escape code in front of "usage:". Only the text is under test.
        usage = re.sub(r"\x1b\[[0-9;]*m", "", create_parser().format_usage())
        self.assertTrue(usage.startswith("usage: snaffle"), usage)

    def test_every_command_is_a_method_the_client_accepts(self) -> None:
        """Test the CLI's subcommands and the client's methods are the same set.

        The methods are listed twice, in `COMMANDS` and in
        `HTTPClient.ALLOWED_METHODS`, because the CLI cannot import the client on
        its help path (ADR 0002). A subcommand the client rejects fails only when
        it is run, and a method missing from `COMMANDS` cannot be sent from the
        command line.
        """
        self.assertEqual(
            {command.method for command in COMMANDS}, HTTPClient.ALLOWED_METHODS
        )

    @patch(MAKE_REQUEST)
    def test_no_redirects_applies_to_every_method(self, request: MagicMock) -> None:
        """Forward the opt-out through the same keyword as the Python API."""
        request.return_value = self._build_response(status_code=302, text="")
        url = "http://127.0.0.1:9/"
        for command in COMMANDS:
            with (
                self.subTest(method=command.method),
                patch("sys.stdout", new=io.StringIO()),
            ):
                request.reset_mock()
                self.assertEqual(main([command.method, url, "--no-redirects"]), 0)
                request.assert_called_once_with(
                    command.method, url, allow_redirects=False
                )

    def test_the_default_timeout_is_the_clients(self) -> None:
        """Test a run without `-t` sends the timeout the client defaults to.

        The CLI always passes a timeout, so a default that drifted from the
        client's would change every request sent without `-t`.
        """
        client_default = inspect.signature(HTTPClient).parameters["timeout"].default
        args = create_parser().parse_args(["GET", "https://api.example.com"])

        self.assertEqual(args.timeout, client_default)

    def test_the_stated_progress_threshold_is_the_clients(self) -> None:
        """Test the help text and examples state the client's size for a bar."""
        self.assertEqual(
            _PROGRESS_THRESHOLD_MIB * 1024 * 1024, HTTPClient.MIN_SIZE_FOR_PROGRESS
        )
        self.assertIn(f"larger than {_PROGRESS_THRESHOLD_MIB}MB", EXAMPLES)

    def test_invalid_input_does_not_import_the_http_stack(self) -> None:
        """Header, JSON and timeout errors need no client or progress bar."""
        probe = (
            "import sys; from snaffle.cli import main; "
            "code = main(sys.argv[1:]); "
            "sys.exit(code != 1 or 'requests' in sys.modules or 'tqdm' in sys.modules)"
        )
        for flag, value in (
            ("-d", "{bad"),
            ("-H", "broken"),
            ("-H", "Bad Name: value"),
            ("-H", "Authorization: test\nvalue"),
            ("-t", "0"),
            ("-t", "-1"),
            ("--timeout", "9223372037"),
        ):
            with self.subTest(flag=flag, value=value):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        probe,
                        "POST",
                        "http://127.0.0.1:9/",
                        flag,
                        value,
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result)

    def test_help_path_does_not_import_requests(self) -> None:
        """Guard the start-up win: help must not drag in the HTTP stack."""
        # The help text lands in the subprocess's captured stdout; only the
        # exit status matters here.
        probe = (
            "import sys; from snaffle.cli import main; main(['HELP']);"
            " sys.exit('requests' in sys.modules or 'tqdm' in sys.modules)"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True
        )
        self.assertEqual(
            result.returncode, 0, f"unexpected import on the help path: {result}"
        )


class TestIndentBudget(unittest.TestCase):
    """Test cases for the limit on how much indentation a body may need."""

    @staticmethod
    def _nested(depth: int, *, wrap: bool = False) -> Any:
        """Builds a value whose deepest container sits `depth` levels down."""
        value: Any = []
        for _ in range(depth - 1):
            value = {"k": value} if wrap else [value]
        return value

    def test_it_counts_four_spaces_per_level_on_every_line(self) -> None:
        """Test the total for a small value, worked out by hand.

        `[[1, 2, 3]]` prints one item at depth 1 (4 spaces) and three at depth 2
        (8 spaces each), 28 in all.
        """
        value = [[1, 2, 3]]

        self.assertFalse(_indent_exceeds(value, 28))
        self.assertTrue(_indent_exceeds(value, 27))

    def test_objects_count_like_lists(self) -> None:
        """Test the walk follows dict values, one line per key."""
        value = {"a": {"b": 1, "c": 2, "d": 3}}

        self.assertFalse(_indent_exceeds(value, 28))
        self.assertTrue(_indent_exceeds(value, 27))

    def test_the_deepest_branch_counts_however_narrow(self) -> None:
        """Test one deep branch among shallow items is found."""
        deep = self._nested(1_000)

        self.assertFalse(_indent_exceeds([1, "x", deep, None], 10_000_000))
        self.assertTrue(_indent_exceeds([1, "x", deep, None], 1_000_000))

    def test_dicts_and_lists_nest_alike(self) -> None:
        """Test both container types are followed to the bottom."""
        for wrap in (False, True):
            with self.subTest(wrap=wrap):
                deep = self._nested(1_000, wrap=wrap)
                self.assertFalse(_indent_exceeds(deep, 2_000_000))
                self.assertTrue(_indent_exceeds(deep, 1_000_000))

    def test_scalars_and_empty_containers_need_no_indentation(self) -> None:
        """Test top-level values that hold no lines are never over budget."""
        for value in (0, "text" * 2_000, None, True, [], {}):
            with self.subTest(value=value):
                self.assertFalse(_indent_exceeds(value, 0))


if __name__ == "__main__":
    unittest.main()
