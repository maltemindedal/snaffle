# CLI reference

Every command and flag `snaffle` accepts, and how it behaves beyond what its
help text says. The commands and flags tables are generated from the parser:
`uv run python -m tests.test_docs_sync --write` rewrites them, and the tests fail
when they differ from the code. The examples on this page are run by
`tests/test_docs.py`, so they show what the program does. For the help text
itself:

```bash
snaffle --help          # every command
snaffle GET --help      # the flags and defaults of one command
snaffle HELP            # the top-level help and worked examples
```

## Invocation

Three entry points run the same code:

```bash
snaffle GET https://httpbin.org/get       # console script
python -m snaffle GET https://httpbin.org/get
uv run snaffle GET https://httpbin.org/get  # inside the uv-managed environment
```

The console script points at `snaffle.__main__:run`, not `cli:main`, so all
three handle `Ctrl+C` identically. They print `Operation cancelled by user` and
exit `0` rather than raising a traceback.

## Commands

<!-- generated: cli-commands -->

| Command | Alias | Takes `-d` | Takes `--progress` |
| --- | --- | --- | --- |
| `HELP` | `help` | no | no |
| `GET` | `get` | no | yes |
| `POST` | `post` | yes | no |
| `PUT` | `put` | yes | no |
| `PATCH` | `patch` | yes | no |
| `DELETE` | `delete` | no | no |
| `HEAD` | `head` | no | no |
| `OPTIONS` | `options` | no | no |

<!-- end -->

A command is spelled in upper case or in lower case. Other spellings are
rejected:

```console
$ snaffle get http://127.0.0.1:9/ -t 0
Error: timeout must be greater than 0
$ echo $?
1
$ snaffle Get http://127.0.0.1:9/
usage: snaffle [-h]
...
snaffle: error: argument command: invalid choice: 'Get'...
$ echo $?
2
```

Running `snaffle` with no command, `snaffle HELP`, or `snaffle help` prints the
top-level help followed by the numbered examples. None of these paths import
`requests`. See [ADR 0002](../architecture/decisions/0002-lazy-imports-on-the-cli-help-path.md).

## Options

<!-- generated: cli-flags -->

| Flag | Value | Default | Commands |
| --- | --- | --- | --- |
| `url` | `URL` | required | every method |
| `-t`, `--timeout` | `TIMEOUT`, an integer | `30` | every method |
| `-H`, `--header` | `HEADER`, repeatable | not set | every method |
| `-v`, `--verbose` | none | off | every method |
| `--no-redirects` | none | off | every method |
| `--progress` | none | off | `GET` |
| `-d`, `--data` | `DATA` | not set | `POST`, `PUT`, `PATCH` |

<!-- end -->

### `-d`, `--data`

Omit `-d` or use `-d ''` to send no body. Use `-d null` to send the JSON
value `null` or `-d '"null"'` to send the string. The CLI uses
`Content-Type: application/json` unless you supply a content type.

The CLI checks that the text is JSON and sends it unchanged, encoded as UTF-8.
Number formats, repeated keys and whitespace reach the server as you typed them.
`NaN` and `Infinity` are not JSON, so they are rejected. So is text that is not
valid UTF-8. You can inspect the prepared request without sending it.

```pycon
>>> from requests import Request
>>> from snaffle.cli import create_parser, _parse_request_kwargs
>>> for text in ("null", '{"price": 1.10}'):
...     args = create_parser().parse_args(["POST", "http://127.0.0.1/", "-d", text])
...     req = Request(args.command, args.url, **_parse_request_kwargs(args)).prepare()
...     print(req.body, req.headers["Content-Type"])
b'null' application/json
b'{"price": 1.10}' application/json
```

```console
$ snaffle POST http://127.0.0.1:9/ -d '{bad'
Error: Invalid JSON data
...
$ echo $?
1
```

There is no flag for a non-JSON body. Sending form data or raw bytes requires
the [Python API](python-api.md).

### `-H`, `--header`

Repeat the flag to send several headers. Each name must be an
[HTTP token](https://www.rfc-editor.org/rfc/rfc9110.html#section-5.6.2).
The CLI accepts empty values and keeps colons inside a value. Use one
line per header. Values must fit the transport's Latin-1 encoding.

```console
$ snaffle GET http://127.0.0.1:9/ -H nocolon
Error: Invalid header format. Use 'Key: Value'.
$ echo $?
1
$ snaffle GET http://127.0.0.1:9/ -H 'Bad Name: value' -v
Error: Invalid header name.
$ echo $?
1
```

### `--no-redirects`

Use this flag to inspect a redirect before deciding whether to send another
request. Snaffle prints the redirect response, including its `Location`
header if present. A redirect can exit successfully even if the server
has not applied a write.

The flag sets the same option as the [Python API](python-api.md#redirects-and-uploads).
It leaves adapter retries in place. The client can still read the redirect
body, so it puts no bound on response size.

```pycon
>>> args = create_parser().parse_args(["GET", "http://127.0.0.1/", "--no-redirects"])
>>> _parse_request_kwargs(args)
{'allow_redirects': False}
```

### `--progress`

Draw a `tqdm` progress bar while the body downloads, once the response's
`Content-Length` reaches `HTTPClient.MIN_SIZE_FOR_PROGRESS`; below that the
download proceeds silently. `tqdm` writes to stderr, so piping stdout is
unaffected.

Passing `--progress` switches the request to streaming mode. Without it, `GET`
does not stream. See [ADR 0001](../architecture/decisions/0001-selective-retries-and-connection-pooling.md).

Only the commands whose help lists `--progress` accept it:

```console
$ snaffle POST http://127.0.0.1:9/ --progress
usage: snaffle [-h]
...
snaffle: error: unrecognized arguments: --progress
$ echo $?
2
```

### `-t`, `--timeout`

Use a positive whole number of seconds for the connection and read timeouts.
The CLI rejects values that overflow the socket timeout before sending a
request.

```console
$ snaffle GET http://127.0.0.1:9/ -t 10000000000
Error: timeout is too large
$ echo $?
1
```

A server that keeps sending data can take longer than the timeout to finish.
Redirects, retry attempts and backoff also add time. See
[troubleshooting](../guides/troubleshooting.md#a-request-hangs-then-fails).

## Output format

Snaffle writes the status line, every response header, and the body. For a 4xx
or 5xx status, an `Error:` line and an empty line come first. A JSON body is pretty-printed; other bodies are printed verbatim. So is
JSON whose indentation alone would be many times the size of the body, because
every line starts with four spaces per level of depth and a deeply nested body
can need thousands of times its own size to print. Ordinary JSON never gets near
that. An empty or whitespace-only body omits the `Response Body:` section. The
whole response is assembled in memory and written to stdout in one call.

A character that the encoding of stdout cannot represent, such as `→` when
output is redirected on a system whose encoding is cp1252 or ASCII, is written
as a backslash escape (`→`) instead of failing the whole response, unless
you chose another handler, such as `PYTHONIOENCODING=ascii:replace`, which is
kept. On a terminal, control characters in text the server chose are escaped
too; see the [security notes](#security-notes).

```
Status Code: 200

Headers:
content-type: application/json
content-length: 292

Response Body:
{
    "args": {},
    "url": "https://httpbin.org/get"
}
```

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The request succeeded, help was printed, or the user pressed `Ctrl+C`. |
| `1` | The input or the request failed: Snaffle prints `Error: ...` and why. |
| `2` | argparse rejected the command line and printed the usage. |

The client calls `raise_for_status()` on the final response. A 4xx or 5xx
status prints `Error: HTTP error occurred: ...`, then the response, and exits
`1`. A final `304 Not Modified` passes that check. If a reader closes the pipe
early, the CLI exits `1` without printing a traceback.

```pycon
>>> from requests import Response
>>> response = Response()
>>> response.status_code = 304
>>> response.raise_for_status()
```

Exit `0` alone cannot confirm a write. If you interrupt a request, check
the result at the server before sending it again.

`snaffle.cli.main` returns `0` and `1`, which is where the mapping is decided;
`snaffle.__main__.run` passes that return value to `sys.exit`. The closed pipe
is the one `1` that `run` decides itself, by catching `BrokenPipeError`. `2`
never passes through `main`, because argparse exits from inside `parse_args`.

## Security notes

Snaffle is a thin layer over `requests`, so it inherits `requests` defaults.
Some of them surprise people who put credentials on the command line.

- **Environment and `~/.netrc`.** `requests` reads `HTTP_PROXY`, `HTTPS_PROXY`,
  `NO_PROXY`, `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE` from the environment,
  and credentials from `~/.netrc`. An `Authorization` header passed with `-H`
  wins over a `~/.netrc` entry for the host. Without the header, the entry is
  used and `-v` does not show it. After a redirect to another host, `requests`
  drops the header and uses the entry for the new host, if there is one.
- **Redirects.** A server can redirect the CLI to another host, including an
  internal address. A 307 or 308 can send the method and body again.
  Snaffle removes `X-Api-Key` if the scheme, host or effective port changes.
  `requests` strips `Authorization` on a change of hostname and rebuilds
  cookies from the cookie jar. Other custom headers can reach the new
  host. Use [`--no-redirects`](#--no-redirects) to stop before the next hop.
- **Terminal output.** A server chooses its headers, a plain-text body and the
  reason phrase in an error message, and an escape sequence in them can retitle
  your terminal window, clear or rewrite the screen, or write to the clipboard.
  When stdout is a terminal, control characters in them (C0 and C1 controls and
  DEL, and a carriage return that does not start a CRLF) are shown as `\xNN`
  instead of being obeyed; tab, newline and CRLF are kept. This applies to the
  response, to the `Error:` line and to the request and exception lines of `-v`.
  When stdout is not a terminal, a pipe or a file, nothing is escaped and the
  output is what it always was. That is the response as decoded and written in
  the encoding of stdout, not the server's own bytes: a body that is JSON is
  re-serialized, which already escapes control characters, and a Latin-1 body is
  written as UTF-8.
- **Response size.** Nothing limits how large a response can be, and a small
  compressed one can decode to hundreds of megabytes. A server you do not trust
  can use that to exhaust your memory. There is no option for it on the command
  line. A Python caller can limit how much of the final body it keeps. See
  [Limit how much you read](../guides/downloading-large-files.md#limit-how-much-you-read).
- **Secrets on the command line.** Values passed with `-H` and `-d` are visible
  in your shell history and, while the command runs, in the process list.
- **Credentials in a URL.** The user name and password in
  `https://user:password@host/` are sent to the server. Snaffle leaves them out
  of the request line of `-v`, its error messages and the progress label. It
  does the same for a redirect target or proxy in an error message. The path and
  query string are always shown, so a token there is visible. Percent-encode a
  `/`, `?`, `#` or `@` in a password. A raw `/`, `?` or `#` ends the host part,
  so what follows can count as the path and be shown. For example,
  `http://user:80/word@host/` is a request to a host named `user`. A usage error
  from argparse repeats the argument as you typed it.
- **Verbose output.** `-v` prints the request's headers and JSON body and the
  response's headers to stdout, prefixed `[VERBOSE]`. The values of the
  `Authorization`, `Proxy-Authorization`, `Cookie` and `X-Api-Key` request
  headers are replaced by `<redacted>`. The same applies to the `auth`,
  `cookies` and `proxies` arguments of the Python API. The JSON body, `data`,
  `params`, other headers, the rest of the URL and response headers such as
  `Set-Cookie` and `Location` are still visible. A server may also echo a secret
  in its response.
  `snaffle GET URL -v > file` saves both the response and verbose output.
  Edit the output before pasting it into an issue or a log.
  `HTTPClient(verbose=True)` behaves the same way.

## What the CLI does not expose

These are available only through the [Python API](python-api.md):

- `retries`. The CLI always uses the client's default.
- Non-JSON request bodies (`data=`, `files=`).
- Query parameters as a mapping (`params=`). Put them in the URL instead.
- Response objects. The CLI prints and discards.
