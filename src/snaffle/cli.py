"""Parse HTTP commands and print their responses.

The CLI accepts GET, POST, PUT, PATCH, DELETE, HEAD, and OPTIONS requests with
custom headers and JSON bodies.

The HTTP client (and with it ``requests``) is imported lazily so that ``--help``,
``HELP`` and argument errors do not pay for the network stack they never use.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
import textwrap
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn, TypedDict

from snaffle._terminal import for_stdout
from snaffle.exceptions import HTTPClientError, ResponseError

if TYPE_CHECKING:
    # Type-only, so the help paths still avoid importing the HTTP stack.
    import requests


class RequestKwargs(TypedDict, total=False):
    """Typed keyword arguments passed to the HTTP client."""

    data: bytes
    headers: dict[str, str]
    allow_redirects: bool


EXAMPLES = textwrap.dedent(
    """
     Examples:
          1. Normal GET request:
              snaffle GET https://httpbin.org/get

          2. GET request with progress bar (for files larger than 5MB):
              snaffle GET https://example.com/large-file.zip --progress

          3. GET request with verbose mode to see retry logs and detailed output:
              snaffle GET https://httpbin.org/get --verbose

          4. GET request with a custom header (e.g., Authorization token):
              snaffle GET https://httpbin.org/headers -H "Authorization: Bearer your_token_here"

          5. POST request with JSON data and custom Content-Type header:
              snaffle POST https://httpbin.org/post -d '{"key": "value"}' -H "Content-Type: application/json"

          6. PUT request example to update a resource:
              snaffle PUT https://httpbin.org/put -d '{"name": "New Name"}' -H "Content-Type: application/json"

          7. PATCH request example to partially update a resource:
              snaffle PATCH https://httpbin.org/patch -d '{"email": "user@example.com"}' -H "Content-Type: application/json"

          8. DELETE request to remove a resource:
              snaffle DELETE https://httpbin.org/delete

          9. HEAD request to fetch only headers:
              snaffle HEAD https://httpbin.org/get

          10. OPTIONS request to check allowed methods:
              snaffle OPTIONS https://httpbin.org/get

          11. Show help message:
              snaffle HELP

          12. Inspect a redirect without following it:
              snaffle GET https://example.com/ --no-redirects
     """
)


class Command(NamedTuple):
    """A supported HTTP method and the optional arguments its subcommand takes."""

    method: str
    #: Example body shown in `-d/--data` help; None means the method takes no body.
    data_example: str | None = None
    accepts_progress: bool = False


COMMANDS: tuple[Command, ...] = (
    Command("GET", accepts_progress=True),
    Command("POST", data_example='{"key": "value"}'),
    Command("PUT", data_example='{"name": "New Name"}'),
    Command("PATCH", data_example='{"email": "user@example.com"}'),
    Command("DELETE"),
    Command("HEAD"),
    Command("OPTIONS"),
)

# Two of the client's defaults, which the help text states. The help paths
# cannot import the client to read them (ADR 0002), so they are repeated here,
# and `tests/test_cli.py` checks that they still match.
_DEFAULT_TIMEOUT = 30
_PROGRESS_THRESHOLD_MIB = 5

# CPython converts socket timeouts to signed 64-bit nanoseconds.
_MAX_TIMEOUT_SECONDS = (2**63 - 1) // 1_000_000_000


def _parse_headers(header_args: Sequence[str] | None) -> dict[str, str] | None:
    """Parses repeated header arguments into a dictionary."""
    if header_args is None or len(header_args) == 0:
        return None

    headers: dict[str, str] = {}
    for item in header_args:
        if ":" not in item:
            raise ValueError("Invalid header format. Use 'Key: Value'.")

        key, value = item.split(":", 1)
        key = key.strip(" \t")
        # RFC 9110 sections 5.1, 5.5 and 5.6.2. Check before trimming the
        # value so a trailing newline cannot disappear. Never echo the input.
        if not re.fullmatch(r"[a-zA-Z0-9!#$%&'*+.^_`|~-]+", key):
            raise ValueError("Invalid header name.")
        if not re.fullmatch(r"[\t\x20-\x7e\x80-\xff]*", value):
            raise ValueError("Invalid header value.")
        headers[key] = value.strip()

    return headers or None


def _reject_constant(name: str) -> NoReturn:
    """Rejects `NaN` and the infinities, which Python reads but JSON lacks."""
    raise json.JSONDecodeError("Not a JSON value", name, 0)


def _json_body(text: str) -> bytes:
    """Checks that `text` is JSON and returns it unchanged as UTF-8.

    Encoding a parsed copy would rewrite numbers and drop repeated keys.
    """
    try:
        body = text.encode("utf-8")
    except UnicodeEncodeError:
        # Python decodes an invalid byte in an argument to a lone surrogate.
        # The original error quotes the input.
        raise ValueError("JSON data is not valid UTF-8.") from None
    # Numbers stay text, so one that Python cannot hold is still valid.
    json.loads(text, parse_int=str, parse_float=str, parse_constant=_reject_constant)
    return body


def _parse_request_kwargs(args: argparse.Namespace) -> RequestKwargs:
    """Builds keyword arguments for the HTTP client call."""
    kwargs: RequestKwargs = {}

    if args.no_redirects:
        kwargs["allow_redirects"] = False

    data = getattr(args, "data", None)
    if data:
        kwargs["data"] = _json_body(data)

    headers = _parse_headers(getattr(args, "header", None)) or {}
    if "data" in kwargs and not any(name.lower() == "content-type" for name in headers):
        headers["Content-Type"] = "application/json"
    if headers:
        kwargs["headers"] = headers

    return kwargs


# `json.dumps(indent=4)` starts every line with four spaces per level of depth,
# so the indentation of a deeply nested body grows with the square of the depth
# and, for a wide one, with its width as well. A server chooses the body, and a
# 200 KB one can need 400 MB to print. JSON whose indentation would exceed both
# this floor and this multiple of the body is printed as received. Real
# documents stay far below it: GeoJSON, which nests deeply, indents to about six
# times its size.
_INDENT_FLOOR = 8 * 1024 * 1024
_INDENT_RATIO = 64


def _indent_exceeds(value: Any, budget: int) -> bool:
    """Reports whether indenting `value` would write more than `budget` spaces.

    Counts one indent per line, level by level, without building any of them.
    """
    spaces = 0
    depth = 0
    level = [value] if isinstance(value, (list, dict)) else []
    while level:
        depth += 1
        spaces += 4 * depth * sum(map(len, level))
        if spaces > budget:
            return True
        level = [
            child
            for node in level
            for child in (node.values() if isinstance(node, dict) else node)
            if isinstance(child, (list, dict))
        ]
    return False


def _pretty(text: str) -> str:
    """Returns `text` indented if it is JSON of sane size, else unchanged."""
    # A body nested deeply enough to exhaust the parser raises `RecursionError`,
    # which is not a `ValueError`.
    with contextlib.suppress(ValueError, RecursionError):
        value = json.loads(text)
        if not _indent_exceeds(value, max(_INDENT_FLOOR, _INDENT_RATIO * len(text))):
            return json.dumps(value, indent=4)
    return text


def _emit_response(response: requests.Response) -> None:
    """Prints a formatted HTTP response using a single buffered write."""
    parts = [f"Status Code: {response.status_code}\n", "\nHeaders:\n"]
    parts.extend(f"{key}: {value}\n" for key, value in response.headers.items())

    try:
        text = response.text
    except OSError:
        # With `--progress`, the body of an error response can break off after
        # the client has reported its status. Requests read errors are OSErrors.
        text = ""
        parts.append("\nError: the response body could not be read\n")
    if text.strip():
        parts.append("\nResponse Body:\n")
        parts.append(_pretty(text))
        parts.append("\n")

    sys.stdout.write(for_stdout("".join(parts)))


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the shared URL, timeout, header, and verbosity arguments.

    Args:
        parser (argparse.ArgumentParser): The parser to update.
    """
    parser.add_argument("url", help="Target URL")
    parser.add_argument(
        "-t",
        "--timeout",
        type=int,
        default=_DEFAULT_TIMEOUT,
        help=f"Request timeout in seconds (default: {_DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "-H",
        "--header",
        action="append",
        help="HTTP header in 'Key: Value' format. Can be used multiple times.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose logging for debugging.",
    )
    parser.add_argument(
        "--no-redirects",
        action="store_true",
        help="Show the redirect response without sending a request to its destination.",
    )


def create_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser and its method subcommands.

    Returns:
        argparse.ArgumentParser: The configured argument parser.
    """
    *others, last = (command.method for command in COMMANDS)
    parser = argparse.ArgumentParser(
        # Pinned so `snaffle`, `python -m snaffle`, and a direct script call all
        # print the same usage line instead of echoing the interpreter path.
        prog="snaffle",
        description=(
            f"HTTP CLI client supporting {', '.join(others)}, and {last} methods"
        ),
        add_help=True,
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")
    subparsers.add_parser(
        "HELP", help="Show detailed help and examples", aliases=["help"]
    )

    for command in COMMANDS:
        method = command.method
        article = "an" if method == "OPTIONS" else "a"
        sub = subparsers.add_parser(
            method,
            help=f"Make {article} {method} request",
            aliases=[method.lower()],
        )
        add_common_arguments(sub)
        if command.data_example is not None:
            sub.add_argument(
                "-d",
                "--data",
                help=f"JSON data for request body. Example: '{command.data_example}'",
            )
        if command.accepts_progress:
            sub.add_argument(
                "--progress",
                action="store_true",
                help=(
                    "Show progress bar for downloads larger than "
                    f"{_PROGRESS_THRESHOLD_MIB}MB"
                ),
            )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run the requested command, and return its exit code.

    It returns the exit code rather than raising ``SystemExit``, so the whole
    error-to-code mapping is readable here and testable without a subprocess.
    ``snaffle.__main__.run`` is what turns the code into a process exit. The one
    code this function cannot return is ``2``: ``argparse`` exits with it from
    inside ``parse_args`` below, before there is anything to return.

    Args:
        argv (Sequence[str], optional): Arguments to parse. Defaults to ``sys.argv``.

    Returns:
        int: ``0`` when the request succeeded or help was printed; ``1`` for an
        invalid JSON body, a malformed ``-H`` header, an out-of-range timeout,
        or any ``HTTPClientError``.
    """
    parser = create_parser()
    args = parser.parse_args(argv)

    command = args.command.upper() if args.command else None

    if not command or command == "HELP":
        parser.print_help()
        print("\n")
        print(EXAMPLES)
        return 0

    try:
        kwargs = _parse_request_kwargs(args)
        if args.timeout <= 0:
            raise ValueError("timeout must be greater than 0")
        if args.timeout > _MAX_TIMEOUT_SECONDS:
            raise ValueError("timeout is too large")

        # Keep help and input parsing independent of the HTTP stack (ADR 0002).
        from snaffle.http_client import HTTPClient

        with HTTPClient(
            timeout=args.timeout,
            verbose=args.verbose,
            show_progress=getattr(args, "progress", False),
        ) as client:
            _emit_response(client.make_request(command, args.url, **kwargs))

    except json.JSONDecodeError:
        print("Error: Invalid JSON data")
        print("Make sure your JSON data is properly formatted.")
        print('Example: \'{"key": "value"}\'')
        return 1
    except RecursionError:
        # The JSON argument can exhaust the parser. Without one, this is a bug.
        if not getattr(args, "data", None):
            raise
        print("Error: Data nested too deeply")
        return 1
    except ResponseError as error:
        print(for_stdout(f"Error: {error}"))
        # The body often says what was wrong with the request. The client read
        # it before it closed the session.
        response = getattr(error.__cause__, "response", None)
        if response is not None:
            print()
            _emit_response(response)
        return 1
    except (ValueError, HTTPClientError) as error:
        # json.JSONDecodeError is a ValueError, so it must be caught above this.
        print(for_stdout(f"Error: {error}"))
        return 1

    return 0
