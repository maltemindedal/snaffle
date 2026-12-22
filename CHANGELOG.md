# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- Snaffle now requires urllib3 2.8.1 or later. Earlier versions could repeat
  data from a gzip response or exhaust memory while reading a chunked body.
  The [upstream release](https://github.com/urllib3/urllib3/releases/tag/2.8.1)
  also fixes issues with proxy headers and the optional brotlicffi decoder.
  Run `uv sync --locked` in an updated clone to install the fix.

- The `speedups` extra now requires brotli 1.2.1 or later. Version 1.2.0 has
  an out-of-bounds write in its decoder
  ([CVE-2026-111497](https://github.com/advisories/GHSA-9v8h-qqgm-4m35)).
  A server could use a crafted compressed response to crash the client,
  read its memory or possibly run code. An environment that already holds
  1.2.0 keeps it until you update it. Run
  `uv sync --locked --extra speedups` in an updated clone. In any other
  environment, run `uv pip install --upgrade "brotli>=1.2.1"`. An
  environment without a Brotli decoder is not affected. If you installed
  brotlicffi yourself, upgrade it to 1.2.1.0 or later. It has the same flaw
  and urllib3 prefers it to brotli.

- The lockfile moves certifi from 2026.7.22 to 2026.11.20. The older version
  trusts an emSign root certificate whose intermediate keys were compromised
  ([CVE-2026-144304](https://github.com/certifi/python-certifi/security/advisories/GHSA-6q48-6c7w-9gw2)).
  An attacker on the network path with one of those keys could intercept
  HTTPS requests. Run `uv sync --locked` in an updated clone, with
  `--extra speedups` if you use it. Installing the wheel does not replace an
  older certifi, so run `uv pip install --upgrade certifi` in that
  environment.

- The default client stops on transport errors that urllib3 classifies as
  `other`, including TLS errors. Retrying them could repeat a write after
  the server had received it. A failure to establish a connection still
  permits another attempt.

- Verbose request logs now hide `X-Api-Key`. The default client also drops
  that header if a redirect changes the scheme, host or effective port.
  If you sent the same key to another origin through a redirect, check the
  destination and send a separate request. A session you provide keeps its
  own redirect policy. Other custom headers and request bodies can still
  reach a redirect destination.

- The CLI checks each `-H` name and value before sending a request. It now
  rejects malformed headers without printing their contents, even with
  `--verbose`. Previously an invalid name could reach the server and an
  error message could include a rejected credential.

- Snaffle no longer shows the user name and password of a URL such as
  `https://user:password@host/`. A 401 or a refused connection printed them
  even without `--verbose`. They also appeared in the exception message, the
  verbose request line and the progress label. The same now holds for a
  redirect target or a proxy URL in an error message. The request still
  sends them. The original exception on `__cause__` keeps the full URL, so a
  Python traceback can still show it. Query strings stay visible. If you
  logged such errors, check the logs and change the password.

- On a terminal, the verbose request line now shows control characters in
  the URL as `\xNN`. A URL from another program could previously use them to
  retitle the window or clear the screen. Piped output is unchanged.

### Fixed

- An `Authorization` header you set now wins over a `~/.netrc` entry for the
  host, with `-H` and in the default client. Previously the entry replaced it
  without a message, so the server saw another identity than the one you
  chose. The same holds after a redirect that keeps the header. Without the header the entry is still used. If you relied
  on the entry, leave the header out. A session you provide keeps the
  behaviour of `requests`.

- The source archive now includes the helpers, documentation and lockfile
  needed to [run its tests](CONTRIBUTING.md#testing-a-source-archive).
  Previously the tests failed to import outside a checkout. The installed
  wheel is unchanged.

- The CLI now reports `Error: timeout is too large` and exits with status 1
  when an integer timeout would overflow the socket timer. Previously it
  printed a traceback. It checks the timeout before loading the HTTP client.

- The default client raises `HTTPClientError` if a retry or redirect would
  resend a one-shot upload after reading it. A second `PUT` could previously
  replace the original data with an empty body and report success. You can
  still stream an iterator once. Use bytes or a seekable binary file when
  the client needs to repeat an upload. A session you provide continues to
  use its own adapters.

- A malformed reply now raises `HTTPClientError`, with the original error as
  `__cause__`. A redirect to an invalid address, a broken redirect body or an
  oversized `Retry-After` could previously raise `ValueError`, or another
  error outside the documented ones, after the server had received the
  request. The API reference says `ValueError` means that nothing was sent,
  so a caller could repeat a write by mistake. In some of these cases the
  CLI printed a traceback. It now prints an error and exits with status 1.
  An unsupported method still raises `ValueError`. A bad request argument,
  such as a header value that cannot be encoded, and a `ValueError` from
  your own upload generator are now wrapped as well. If you catch
  `ValueError` for those, catch `HTTPClientError` instead. A
  `Content-Length` too large for any buffer no longer makes the progress
  bar raise `OverflowError`.

- `-d null` now sends the JSON value `null` and keeps any content type you
  supply. Previously the CLI omitted the body. Omit `-d` or use `-d ''` if
  you want an empty body.

- `-d` now sends your JSON text unchanged, as UTF-8. Previously the CLI parsed
  it and encoded the result, so `1.10` arrived as `1.1`, a repeated key was
  dropped and `é` became `\u00e9`. Whitespace is now sent too. A number that
  Python cannot represent, such as `1e400`, is no longer rejected. `NaN` and
  `Infinity` are now reported as invalid JSON. Data that is not valid UTF-8 is
  rejected before a request. Previously the CLI sent it in an altered form.
  With `-v`, the request line shows the body as `'data': b'...'` instead of
  `'json': {...}`, with the `Content-Type` header the CLI adds.

- When a JSON argument is too deeply nested to parse, the CLI now prints an
  error and exits with status 1 without a traceback. Malformed JSON and header
  arguments fail before the HTTP client loads.

- Snaffle now closes the response if you interrupt a progress download or
  verbose output fails before you receive the stream. It discards the partial
  buffer. If cleanup also fails, you still see the original download error.

- Snaffle now requires Requests 2.34.2 or later, including when you install
  the wheel. Earlier installations could drop a leading slash from a path
  such as `//files`, breaking signed URLs. A `NO_PROXY` entry for `example.test`
  now covers that domain and its subdomains while `notexample.test` still
  uses the configured proxy. The locked installation already had both fixes.

### Added

- The CLI now prints the status, headers and body of a 4xx or 5xx response
  after the `Error:` line. Previously it showed that line only, so a server's
  explanation of what was wrong was lost. The line itself, its place on stdout
  and exit status 1 are unchanged. A response can hold a secret, such as a
  `Set-Cookie` header, so check the output before you share it.

- Use `--no-redirects` to see the redirect response without sending a
  request to its destination. Check the status and `Location` before
  following it. This option leaves the retry policy unchanged.

### Removed

- Snaffle now requires Python 3.11 or newer. Python 3.10 no longer receives
  [security updates](https://peps.python.org/pep-0619/). If your checkout
  uses Python 3.10, run `uv sync --locked --python 3.11` to replace the
  environment before running Snaffle.

## [3.1.0] - 2026-09-29

### Security

- The `urllib3` floor is now 2.8.0, which fixes three advisories. Two can be
  reached by a hostile server through any response snaffle reads:
  `GHSA-vxq7-64xx-v4gw` (a chunk-size line of unbounded length was buffered in
  memory; one response pushed a client's memory use up by more than 500 MiB) and
  `GHSA-gh4c-6fx4-qh6g` (chunked `deflate` streaming could loop forever). The
  third, `GHSA-8988-9cw3-xx77`, is about the TLS settings for an HTTPS proxy
  being ignored. It matters only when `HTTPS_PROXY` points at an `https://`
  proxy, and urllib3 warns that a setup which relied on the old behavior may need
  changes. A response with an oversized chunk-size line now fails as
  `HTTPClientError`. urllib3 2.8.0 also parses URLs more strictly: a host
  containing a raw space, a control character or a percent-encoded control
  character is rejected while parsing, so `http://exa mple.com/` now raises
  `HTTPClientError` ("Request failed: ...") instead of `HTTPConnectionError`
  after a failed DNS lookup, and some malformed-URL messages read differently.
  Header values that were folded over several lines are now joined with spaces.
  The exit code of the CLI is `1` either way.
- A server can no longer drive your terminal through the CLI's output. Headers, a
  plain-text body and the reason phrase in an error message are chosen by the
  server, and written raw to a terminal an escape sequence in them can retitle
  the window, clear or rewrite the screen (to forge output), or write to the
  clipboard where the terminal allows it. When stdout is a terminal, the CLI now
  shows control characters in that text as `\xNN`: C0 and C1 controls, DEL, and a
  carriage return that does not start a CRLF. Tab, newline and CRLF are kept.
  This covers the response, the `Error:` line and the exception lines that `-v`
  prints. Output that is not a terminal, a pipe or a file, is unchanged byte for
  byte, so scripts see what the server sent. A response that contains
  colour codes on purpose now shows them as text on a terminal.
- `--verbose` (and `HTTPClient(verbose=True)`) no longer prints credentials. It
  wrote the whole request to stdout, so a bearer token passed with `-H`, a
  cookie, or a password in `auth=` ended up in bug reports, CI logs and, with
  `> file`, in the saved response. The values of the `Authorization`,
  `Proxy-Authorization` and `Cookie` request headers, matched without regard to
  case and whether the name is `str` or `bytes`, and of the `auth`, `cookies` and
  `proxies` arguments are now shown as `<redacted>`, and the request still
  carries the real values. Nothing else changes: the JSON body, `data`,
  `params`, other headers (`X-Api-Key` included), the URL and the response's
  headers are printed as before, so a password inside a `-d` body or a
  `Set-Cookie` from the server is still visible.
- A `Retry-After` header is now honoured for at most two minutes per retry. urllib3
  allows six hours, so a server, or a misconfigured proxy, that answered a `GET`,
  `HEAD`, `PUT`, `DELETE` or `OPTIONS` with a retryable status and
  `Retry-After: 99999` held a client with the default three attempts for twelve
  hours, silently: `--timeout` does not bound the sleep and `-v` prints nothing
  during it. A server that asks for longer is now waited on for two minutes.
- The `tqdm` floor is now 4.66.3. 4.66.0 to 4.66.2 are affected by
  `GHSA-g7vv-2v7x-gj9p` (`CVE-2024-34062`, low severity, argument injection in
  the `python -m tqdm` command line). snaffle only calls the `tqdm()` API, so it
  was not reachable, but a floor should not admit a version with a published
  advisory.

### Fixed

- The documentation said every keyword argument passes straight through to
  `requests.Session.request`. `timeout` does not: the client sets it, so
  `client.get(url, timeout=5)` raises `TypeError` (`got multiple values for
  keyword argument 'timeout'`), as does passing `method` or `url` by keyword.
  Behaviour is unchanged; the API reference, the library guide and the docstring
  of `make_request` now say so, and that a different timeout means a client built
  with it.
- The documentation said a read timeout is an `HTTPClientError`. For `GET`, `HEAD`,
  `PUT`, `DELETE` and `OPTIONS` it is an `HTTPConnectionError`: urllib3 retries
  the read timeout and, when the attempts are spent, raises `MaxRetryError`,
  which `requests` turns into a `ConnectionError`. Only a `POST` or `PATCH`,
  which is never replayed after a read failure, reaches `HTTPClientError`. So a
  server that accepts a connection and then stops answering makes a `GET` report
  `Error: Failed to connect to ...`. A stall after the headers, part-way through
  the body, is different: `requests` raises `ConnectionError` from the body read
  for every method, `POST` and `PATCH` included, after one attempt, and that is
  an `HTTPConnectionError` without a retry. Behaviour is unchanged; the API
  reference, the library guide and the troubleshooting page now describe both,
  and tests pin the mapping for every method and a stalled body for two.
- A response containing a character that the encoding of stdout cannot represent
  no longer turns a successful request into an error. Writing the response raised
  `UnicodeEncodeError`, so nothing was printed and the exit status was `1`
  (`Error: 'charmap' codec can't encode character ...`) although the server had
  answered `200`. This is what redirected output does by default on Windows, and
  what `PYTHONIOENCODING=ascii` does anywhere. The entry point now configures
  stdout to write such characters as backslash escapes, `\u2192`, and everything
  the encoding can represent is unchanged. The same applied to an `Error:` line
  that names a URL with such a character, which raised a traceback. Only the
  default handler, `strict`, is replaced: `PYTHONIOENCODING=ascii:replace` or
  `:ignore`, and the `surrogateescape` that `LC_ALL=C` selects, are honoured as
  before.
- The large-download guide claimed that letting `requests` read a `GET` body in
  one pass is faster than draining it. It is not, for bodies of about 1 MiB and
  up: `requests` reads in 10 KiB chunks where the progress path reads
  `DOWNLOAD_CHUNK_SIZE` (64 KiB), and against a local server the plain read was
  roughly 1.5 to 2 times slower at 1 MiB and 10 MiB, and 5 to 13% slower at 100
  KiB. The figures vary from run to run. The default is unchanged; the guide now gives the reason that does hold, which is that no
  response is left streaming with nothing reading it.
- The progress bar no longer runs past 100% for a compressed download. Its total
  is the `Content-Length`, which counts the bytes the server sent, but it was
  advanced by the length of each decoded chunk, so a gzip, deflate, Brotli or
  Zstandard response of 5 MiB or more finished at several hundred percent and
  tqdm dropped the total. It now advances by the bytes read off the wire
  (`response.raw.tell()`), and falls back to the decoded length whenever that
  position is missing or does not behave like a byte count: a chunked body, a
  response from a caching session, or a test double. The recipe for driving your own bar in the
  large-download guide had the same flaw and is corrected. The bar is on stderr;
  stdout is unchanged.
- Printing a response into a pipe whose reader has already exited, as in
  `snaffle GET URL | head -1` when the reader quits first, no longer prints a
  `BrokenPipeError` traceback. A large body raised one (exit status `1`); a small
  body, still buffered when the CLI finished, failed during interpreter shutdown
  with `Exception ignored ... BrokenPipeError` and exit status `120`. Both now
  exit `1` with nothing on stderr, following the recipe in the `signal` module
  documentation. Scripts that tested for `120` must test for `1`. `--help` is
  handled by argparse and is unchanged. The entry point also copes with no
  stdout at all (descriptor 1 closed), where the first version of this change
  would have turned `snaffle HELP` from exit `0` into a traceback.
- A JSON response nested too deeply for the parser no longer kills the CLI with
  a `RecursionError` traceback. The nesting exhausts Python's recursion limit,
  which is not a `ValueError`, so the plain-text fallback never ran and nothing
  was printed, not even the status or headers. The body is now printed as text,
  like any other body that is not valid JSON. A server chooses the body, so this
  was remotely triggerable.
- A JSON response whose indentation would be enormous is now printed as
  received instead of being indented. `indent=4` starts every line with four
  spaces per level of depth, so the output of a deeply nested body grows with
  the square of the depth, and with its width as well: 5,000 levels wrote
  100 MB, 990 levels holding 100,000 numbers turned a 202 KB body into 400 MB,
  and on Python 3.14, which parses nesting without a practical limit, a 40 KB
  body nested 20,000 levels needed several gigabytes and exhausted memory. A
  server chooses the body, so this was remotely triggerable. The limit is
  indentation above both 8 MiB and 64 times the size of the body; GeoJSON, which
  nests deeply, indents to about six times its size. Python 3.10 to 3.12
  already refused to print past about 1,000 levels.
- A response whose `Content-Length` is not an integer, such as `abc` or a
  duplicated header that urllib3 joins into `5, 5`, no longer makes a download
  with `show_progress` fail. The progress path called `int()` on the header and
  raised a bare `ValueError` before reading the body, although the same response
  reads fine without `show_progress`. An unparsable length now reads as `0`, the
  same as a missing one: the body is drained and no bar is drawn.
- A host that urllib3 cannot encode, such as `http://a..b/` (an empty label) or
  one with a label over 63 characters, no longer escapes `make_request` as a raw
  `urllib3.exceptions.LocationParseError`. It raises `HTTPClientError`, as the
  API reference already said a malformed URL does. The same held for a server
  that redirects to such a host. The CLI still exits `1`; its message gains the
  usual prefix, `Error: Request failed: Failed to parse: ...`. Code that caught
  `ValueError` around a call to catch this case must catch `HTTPClientError`.
- A `GET` with `show_progress` on that came back as a 4xx or 5xx no longer
  leaves its connection checked out. The request is sent as `stream=True`, and
  the error was raised without reading the body, so the socket stayed open until
  the exception was garbage collected. A script that kept its `ResponseError`
  objects held one socket per failure, and every failure lost connection reuse;
  `client.close()` could not release them. The error body is now read before
  the exception is raised, so `error.__cause__.response.text` still works. If
  that read fails, because the body is truncated, undecodable or stalls until the
  read timeout, the connection is closed and the `ResponseError` with the real
  status is still raised, as before. A large error body is now read in full. A
  caller who passes `stream=True` still gets the response unread.
- The `speedups` extra now installs the codecs urllib3 actually loads. It named
  `zstandard`, which urllib3 stopped using in 2.6.0, so on Python 3.10 to 3.13
  the documented Zstandard negotiation never happened even with the extra
  installed. The extra is now `brotli>=1.2.0` plus `backports-zstd>=1.0.0` on
  Python before 3.14, where Zstandard is in the standard library. The floor for
  `brotli` moves from 1.1 to 1.2.0 because older releases cannot bound
  decompression (`GHSA-2qfp-q593-8484`, a decompression bomb). Anyone who
  installed the extra and imported `zstandard` for their own use must now
  depend on it directly.
- The `-d`/`--data` help text no longer prints a literal `R|` prefix:
  `-d, --data DATA  R|JSON data for request body.` The marker belonged to a
  custom help formatter that was only ever attached to the top-level parser,
  never to the subcommands carrying the marker, so it leaked into the output it
  was meant to control. Both the formatter and the marker are gone.
- Corrected the documented exception mapping, which was wrong in two places.
  Retries exhausted against a server that kept returning a transient status
  raise `ResponseError` carrying the real status, not `HTTPConnectionError`.
  the adapter is built with `raise_on_status=False`, so the last response is
  reported rather than discarded. And a connect timeout raises
  `HTTPConnectionError`, not `HTTPClientError`, because
  `requests.exceptions.ConnectTimeout` subclasses `ConnectionError`. Behaviour is
  unchanged; the documentation now matches it.
- `HTTPClient.allowed_methods` is now the attribute method validation
  reads. It was assigned in `__init__` and documented, but every request
  checked the `ALLOWED_METHODS` class constant instead, so the instance
  attribute did nothing.
- `stream=True` is no longer ignored when `show_progress` is on. A `GET` the
  caller asked to stream now comes back unread, as the API reference, the
  architecture overview and ADR 0001 all already claimed; previously the
  progress bar drained the body anyway and the caller got nothing to iterate.
  A caller who wants both a stream and a bar drives `tqdm` themselves, which is
  what the large-download guide has always said.
- The exit-code table in the CLI reference omitted a path: an argument value the
  client rejects, such as `-t 0`, exits `1` through a `ValueError` from
  `HTTPClient.__init__`. It is now listed, along with a non-integer `-t` under
  code `2`. Behaviour is unchanged; the documentation now matches it.

### Changed

- A download drained through the progress bar (`show_progress`) now holds the
  body once in memory instead of twice at its peak, and finishes about a third
  faster for large bodies. The chunks were collected in a list and then joined,
  which built a second copy of the whole body; they are now written to an
  `io.BytesIO`, whose buffer becomes the response body directly. The response is
  identical: `.content`, `.text`, `.json()` and `iter_content` behave as before.
  This affects library callers; the CLI's own peak is dominated by rendering the
  text.
- `HTTPClient.__enter__` is annotated as returning the type of the client it was
  called on, not always `HTTPClient`. `with PatientClient() as client:`, the
  subclassing pattern the library guide documents, now type-checks as
  `PatientClient`, so a method the subclass adds is no longer reported as
  missing. Annotation only; there is no change at run time.
- The lock file now resolves requests 2.34.2, tqdm 4.70.1, certifi 2026.7.22,
  idna 3.20 and charset-normalizer 3.5.1. Several of these change behavior.
  requests 2.34 no longer collapses a leading `//` in the URL path, so
  `http://host//a` is sent as `GET //a` where 2.33 sent `GET /a`; this fixes
  some presigned URLs. It also stops matching `NO_PROXY` entries greedily, so
  `NO_PROXY=example.com` no longer bypasses the proxy for `notexample.com`, and a
  request that was reaching its host only through that accident now goes through
  the proxy. certifi 2026.7.22 trusts 121 root certificates where 2026.2.25
  trusted 137 (20 removed, 4 added), so a server chaining to one of the removed
  roots no longer verifies. charset-normalizer 3.5 changed its charset
  detection, which can change how a body with no declared charset is decoded.
  These come from the releases, not from snaffle, so they apply to any install
  that resolves those versions, with or without the lock file; the dependency
  floors did not move, so older releases stay allowed, and the lock file only
  makes the newer ones reproducible.
- Relicensed from Apache-2.0 to MIT. The `license` field in `pyproject.toml`
  and the `LICENSE` file both carry the new terms; releases up to and including
  3.0.0 remain available under Apache-2.0.
- `snaffle.__version__` is read from the installed distribution's metadata
  instead of being hard-coded, so the version is declared once, in
  `pyproject.toml`. It resolves lazily through the same PEP 562 hook as
  `HTTPClient`, so `import snaffle` does not pay for the lookup. The value is
  unchanged.
- The CLI dispatches through `HTTPClient.make_request(method, url)` rather than
  looking the per-verb method up by name with `getattr`.
- The progress-bar download moved into a private `snaffle._download` module,
  which owns the decision to drain, the size threshold, the deferred `tqdm`
  import, the chunk loop, and the write-back onto the response.
  `DOWNLOAD_CHUNK_SIZE` and `MIN_SIZE_FOR_PROGRESS` remain public attributes of
  `HTTPClient`, and `ProgressBar` is still importable from
  `snaffle.http_client`. The private `HTTPClient._stream_response` and
  `HTTPClient._create_progress_bar` are gone.
- `snaffle.cli.main` returns an exit code instead of calling `sys.exit`, and
  `snaffle.__main__.run` is now the single process-level exit point, so the
  error-to-code mapping is one visible thing in one module. `argparse` still
  exits `2` from inside `parse_args`; that is a distinct mechanism and is
  documented rather than routed through the return value. Observable behaviour
  is unchanged. Messages, codes, and stdout remain the same, but code that
  embedded `cli.main` and caught `SystemExit` to detect an error must check the
  return value instead.
- The seven verb methods (`get`, `post`, `put`, `patch`, `delete`, `head`,
  `options`) carry a one-line docstring pointing at `make_request` rather than
  restating its arguments and return value seven times over. Signatures and
  behaviour are unchanged; `help()` output is shorter.

### Added

- A section in the large-download guide, "Limit how much you read", and a line in
  the CLI reference's security notes. Nothing bounds the size of a response, and
  a compressed body can decode to far more than was sent: a 299 KiB gzip response
  that decodes to 300 MiB took 314 MiB of memory to read. The guide gives a
  recipe that streams the body and stops at a limit of your choice, which stopped
  that response after 10 MiB with no extra memory. No option was added.
- A "Security notes" section in the CLI reference, documenting behaviors that
  come from `requests` and that surprise people who put credentials on the
  command line: a `~/.netrc` entry overrides `-H "Authorization: ..."`, redirects
  drop `Authorization` but forward other custom headers to a new origin, secrets
  on the command line are visible in history and the process list, and `-v`
  shows every part of a request but the credential headers and arguments. Each
  was checked against the locked `requests`.
- ty as the project's type checker, with every rule at error level
  (`[tool.ty.rules] all = "error"`). It replaces mypy, whose `strict = true`
  configuration was the equivalent bar. Satisfying it added `@override`
  decorators (via `typing_extensions`, since the project floor is 3.10) to the
  test doubles in `tests/test_http_client.py` and corrected two of their
  signatures. `log_message` and `handle_error` collapsed their base class's
  parameters into `*args`, which violated the base signatures they claimed to
  override.
- A `docs/` tree covering the tutorial, how-to guides, CLI and Python API
  reference, and the architecture, including decision records for the retry
  policy, the lazy imports, and the src-layout move. `README.md` is now a front
  door that links into it.
- Test modules for `__init__.py` and `__main__.py`, the two source modules that
  had none. These cover the `Ctrl+C`-exits-`0` contract of the console script,
  the lazy resolution of `HTTPClient` and `__version__`, and a subprocess guard
  that `import snaffle` does not pull in `requests`.
- `HTTPClient` accepts a `session`, so the transport can be substituted at the
  client's own interface instead of by patching `requests.Session.request`.
  That patch point sits below the client and above the adapter, which is where
  urllib3 retries, so it can never observe a retry. The project shipped a false
  claim about `POST` retry behaviour on exactly that mistake. A session mounted
  with a test adapter now observes retries with no socket opened. The parameter
  is last and defaults to `None`, which builds the pooled, retrying session as
  before; a session passed in is used as it arrives, so `retries` does not apply
  to it, and the client closes only a session it built. See ADR 0004.
- ADR 0004, recording session injection. It supersedes only the mitigation in
  ADR 0001's Consequences, which documented the mock trap, but not its decision.

### Removed

- `types-requests`, from the dev dependencies. requests has shipped its own
  inline type annotations since 2.34.0, and the stubs package, frozen at
  requests 2.33, takes precedence over them. Its PyPI page now says to
  uninstall it. The dev group requires `requests>=2.34.2` in its place, so a
  resolution without the lock file cannot lose the annotations. This
  supersedes the note under mypy below that `types-requests` stays. The
  annotations exposed one real error in the tests, an override that returned
  the `ConnectionPool` base class where `HTTPConnectionPool` is expected; it is
  fixed.
- mypy, in favour of ty (see Added). The `[tool.mypy]` configuration is gone
  from `pyproject.toml`, including the `build/` and `dist/` excludes it needed.
  ty honours `.gitignore`, so build output is skipped without configuration.
  `types-requests` stays: ty reads the same stubs for `requests`.
- `snaffle.cli.show_examples` and the `suppress_output` parameter of
  `snaffle.cli.main`. Neither was part of the documented public API, which
  consists of `HTTPClient` and the three exceptions. The flag existed only to quiet
  tests that already redirect stdout.

## [3.0.0] - 2026-07-23

### Changed

- **BREAKING**: the project is named Snaffle. The import package, the
  distribution, and the console script are all `snaffle`:

  ```python
  from snaffle import HTTPClient
  ```

  ```bash
  snaffle GET https://example.com
  ```

## [2.0.0] - 2026-07-23

### Changed

- **BREAKING**: the import package is all-lowercase, per PEP 8 ("Python
  packages should also have short, all-lowercase names").
- Moved the package under `src/`, following the PyPA src-layout recommendation.
  Tests now exercise the installed package rather than the working directory.
- The console script points at `__main__:run` instead of `cli:main`, so it
  handles `Ctrl+C` the same way `python -m` always did. Previously the console
  script exited with a traceback.
- `argparse` usage output is pinned to the command name rather than deriving
  from `sys.argv[0]`.

### Added

- A PEP 561 `py.typed` marker. The package had been `mypy --strict` clean for
  some time, but without this marker downstream type checkers ignored all of
  its annotations.
- `CONTRIBUTING.md`, `CHANGELOG.md`, and `.editorconfig`.

## [1.1.0] - 2026-07-23

### Changed

- The client keeps a pooled `requests.Session` for its lifetime, so repeat
  requests to a host reuse the TCP/TLS connection. A repeat HTTPS request went
  from 24.5 ms to 6.2 ms; 200 requests now open 1 connection instead of 200.
- Retries moved to a urllib3 `Retry` on the session adapter, with exponential
  backoff and `Retry-After` support. Only connection failures and transient
  statuses (408, 425, 429, 500, 502, 503, 504) are retried; a `404` now costs
  one round trip instead of three. Read failures and retryable statuses are not
  retried for `POST`/`PATCH`; connection failures are retried for every method,
  because a request that never reached the server cannot have been acted on
  twice.
- `GET` no longer forces `stream=True` unless `--progress` is passed.
- `HTTPClient` now owns a connection and should be closed; it supports the
  context manager protocol and a `close()` method.
- `DOWNLOAD_CHUNK_SIZE` raised from 8 KiB to 64 KiB.
- CLI start-up fell from 238 ms to 80 ms: `HTTPClient` resolves lazily via
  PEP 562 and `tqdm` is imported only when a progress bar is drawn, so the help
  paths no longer import `requests`.

### Added

- Optional `speedups` extra (`zstandard`, `brotli`) enabling Zstandard and
  Brotli transfer compression.
- Support declared and tested for Python 3.12, 3.13, and 3.14.

## [1.0.0]

- Initial release.
