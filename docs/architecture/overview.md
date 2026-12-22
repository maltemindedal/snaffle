# Architecture overview

Snaffle is a thin, opinionated layer over `requests` and `urllib3`. It exists to
make two things convenient: a readable HTTP CLI, and a client whose retry and
pooling behaviour is decided once rather than at every call site.

It has no plugins, no configuration files, and no state on disk.

## System context

```mermaid
flowchart LR
    user([User]) -->|snaffle GET url| cli[cli.py]
    code([Python code]) -->|client.get url| client[http_client.py]
    cli --> client
    client --> session[requests.Session]
    session --> adapter[HTTPAdapter + urllib3 Retry]
    adapter -->|pooled TCP/TLS| server[(Remote HTTP server)]
```

The only external dependency at runtime is the HTTP stack: `requests`, `tqdm`,
and `urllib3`. There is no database, queue, or service. The artifact is a wheel.

## Modules

| Module | Responsibility |
| --- | --- |
| `__init__.py` | Public API. Re-exports the exceptions eagerly and resolves `HTTPClient` lazily via PEP 562. |
| `__main__.py` | Process entry point for both `python -m snaffle` and the `snaffle` console script. The single process-level exit point: it turns `KeyboardInterrupt` into a clean exit, a closed stdout pipe into a failure exit, and `cli.main`'s returned code into the process status. |
| `cli.py` | Argument parsing, header and body parsing, response rendering, error-to-exit-code mapping. Imports `HTTPClient` only after the help paths have been ruled out. |
| `http_client.py` | The client: session construction, retry policy, method validation, exception translation. Asks `_download` whether to buffer a body, and hands it the response, error or success, when the answer is yes. |
| `_download.py` | Private. Owns the progress-bar download whole: whether to drain, the size threshold, the deferred `tqdm` import, the chunk loop, writing the buffer back onto the response, and reading an error body that the stream left on the socket. |
| `_terminal.py` | Private. Escapes control characters in text the server chose (headers, a text body, error messages) and in the verbose request line when stdout is a terminal, so neither can drive it. Imports only `sys`. |
| `exceptions.py` | The exception classes. No dependencies, not even on `requests`. |

The run-time dependency graph is acyclic and shallow. `exceptions` and
`_terminal` depend on nothing; `_download` depends on the HTTP stack;
`http_client` depends on `exceptions`, `_download`, `_terminal`, and the HTTP
stack; `cli` depends on `exceptions` and `_terminal` at import time and on
`http_client` at call time.

The one edge that runs the other way is type-only: `_download` refers to
`http_client.ProgressBar` under `TYPE_CHECKING`, because the protocol is
documented as part of `http_client`'s API while the code that builds a bar
lives in `_download`. Nothing is imported at run time, so the graph above holds.

`_download` imports `requests` at module scope, as `http_client` does. That is
safe because nothing reaches `_download` except through `http_client`, and
`http_client` itself is only imported once a request is made. See
[ADR 0002](decisions/0002-lazy-imports-on-the-cli-help-path.md). `tqdm`
stays deferred inside `_download`, to a function.

Imports of first-party code are absolute throughout, such as `from snaffle.exceptions
import ...`, never relative.

## Request flow

```mermaid
sequenceDiagram
    participant U as User
    participant M as __main__.run
    participant C as cli.main
    participant H as HTTPClient
    participant S as Session + Adapter

    U->>M: snaffle POST url -d '{"k":"v"}'
    M->>C: main()
    C->>C: create_parser().parse_args()
    Note over C: HELP and error paths return here,<br/>without importing requests
    C->>C: check data with json.loads, parse -H headers
    C->>H: with HTTPClient(timeout, verbose, show_progress)
    H->>S: build session, mount retrying adapter
    C->>H: client.make_request("POST", url, data=..., headers=...)
    H->>H: validate method against ALLOWED_METHODS
    H->>S: request(...)
    S-->>H: Response (after any retries)
    H->>H: raise_for_status()
    H-->>C: requests.Response
    C->>U: status, headers, pretty-printed body
    C->>H: __exit__ -> close()
```

Two properties of this flow are worth naming.

**Retries happen inside the adapter.** urllib3 runs the retry loop below
`Session.request`. `make_request` sees the final response or exception.
A test that mocks `Session.request` cannot observe individual attempts.

**The error boundary is `make_request`.** It translates request failures into
the [public exceptions](../reference/python-api.md#exceptions) and preserves
the cause. A caller reading a stream after the method returns handles its
own read errors.

## Design commitments

### One client, one connection pool

A client holds a `requests.Session` with an `HTTPAdapter` mounted on both
schemes. `POOL_SIZE` controls how many pools the adapter caches and the
number of connections it keeps per pool. Reusing an open connection saves
a TCP and TLS handshake.

The cost is that a client owns an OS resource and must be closed. This is a
deliberate trade. It makes a batch of requests to one host faster, but requires
a context manager. See
[ADR 0001](decisions/0001-selective-retries-and-connection-pooling.md).

The client builds that session unless one is passed to the constructor, which is
where the transport is substituted. In tests, it is the only boundary above
the socket that leaves the retry loop intact. A caller-supplied
session brings its own adapters, so it brings its own retry policy and pool;
`retries` does not reach it. Ownership follows construction: **a client closes
only a session it built**, because one it was given may be shared. See
[ADR 0004](decisions/0004-inject-the-session.md).

### Retries are selective, and asymmetric by method

A connection that never opened can be retried for any method. urllib3
applies a method filter to read errors while waiting for headers and to
retryable statuses. The default adapter disables retries for errors outside
these categories because the method filter does not cover them.
A read failure during body consumption comes after the adapter retry loop.

Redirects happen in the session, above the adapter. The default session
removes `X-Api-Key` on a change of origin. The CLI can opt out of redirects
with `--no-redirects`. See [ADR 0005](decisions/0005-redirect-credentials.md).

A redirect can send a write to a second URL. The default adapter refuses
to send a one-shot upload again. It checks the prepared body so form data,
JSON and multipart uploads already encoded by the session keep their usual
retry behaviour.
See [ADR 0001](decisions/0001-selective-retries-and-connection-pooling.md)
and the [retry reference](../reference/python-api.md#retry-behaviour).

### The help path does not import the network stack

`snaffle HELP`, `snaffle --help`, and argument errors never import `requests`.
`cli.main` defers the import until after the help branch.
`__init__.__getattr__` defers it for library users. A subprocess test asserts
that `requests` is absent from `sys.modules`. See
[ADR 0002](decisions/0002-lazy-imports-on-the-cli-help-path.md).

### `GET` streams only when something consumes the stream

An unread response holds a connection open. Snaffle asks for a stream
when it has a progress bar to feed. An explicit `stream=True` hands
consumption to the caller and suppresses Snaffle's bar. The session can
still read redirect bodies.

That decision lives in `_download.should_buffer`, not in `make_request`, and so
does the handling of the body that follows from it. `make_request` does two
things with the answer: it sets `stream=True`, and it hands the response back to
`_download` once the status is known.
`_download.buffer_into` drains a success, writing `response._content` and
`response._content_consumed`. `_download.release` reads an error body, so the
connection returns to the pool and `.text` stays readable on the exception. An
earlier revision had the decision inline, and the `stream=True` opt-out above
was documented in three places while the code did the opposite.

### The distribution is typed

`ty`, with every rule at error level, covers `src/` and `tests/`. The wheel ships
a PEP 561 `py.typed` marker, verified in CI by unzipping the built wheel.
Downstream type checkers use the annotations with no configuration.

## Testing strategy

Tests are `unittest`, one module per source module. They split into four
kinds:

- Client tests pass a session with a recording adapter mounted on it, and CLI
  tests mock `HTTPClient.make_request`. No test patches `Session.request`, and
  `tests/test_guard_no_session_patch.py` fails the build when one does.
- `TestRetryPolicy` checks `urllib3.util.retry.Retry` directly and verifies the
  policy object without any I/O.
- `TestInjectedSession` and
  `TestRetryWithoutASocket` pass a session to the constructor. Because the
  substitution happens at the client's interface rather than below it, the
  adapter and urllib3's retry loop are still there: `TestRetryWithoutASocket`
  mounts a real adapter over a pool that fails every connection attempt, and
  counts them, without opening a socket.
- `TestRetryAgainstRealServer` starts a
  `ThreadingHTTPServer` on an ephemeral port and counts arriving requests. Its
  subject is the whole stack, end to end. `TestProgressAgainstRealServer` does
  the same for the streaming opt-out, which needs a real body to prove the
  socket is still unread.

The class docstring on `TestRetryPolicy` records why: an earlier revision
claimed "a `POST` is never silently re-sent" on the strength of a
`Session.request` mock, and the claim was wrong.

## Non-goals

Snaffle is not trying to be `curl`, `httpie`, or a general-purpose HTTP toolkit.
It does not:

- write downloaded bodies to files (the CLI prints to stdout),
- support non-JSON request bodies from the command line,
- offer authentication helpers, cookie jars, or session persistence,
- read configuration from files or environment variables,
- expose the retry count as a CLI flag.

Several of these are reachable through the [Python API](../reference/python-api.md)
because forwarding `**kwargs` to `requests` happens to support them. That is a
consequence of the design, not a supported CLI feature.
