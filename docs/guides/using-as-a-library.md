# Use Snaffle as a library

How to drive `HTTPClient` from Python code. For the exhaustive argument list,
see the [Python API reference](../reference/python-api.md).

## Create and release a client

A client owns a pooled connection. Use a context manager so it is released:

```python
from snaffle import HTTPClient

with HTTPClient() as client:
    response = client.get("https://httpbin.org/get")
```

If the client's lifetime does not fit a `with` block, such as one held on a
long-lived object, call `close()` when you are done:

```python
class ApiWrapper:
    def __init__(self) -> None:
        self._client = HTTPClient(timeout=10)

    def close(self) -> None:
        self._client.close()
```

A client that is never closed holds sockets open until garbage collection.

## Reuse one client for a batch

Creating a client per request throws away the connection pool, which is the
reason to reuse the client. Create one, then loop inside it:

```python
with HTTPClient() as client:
    for page in range(10):
        response = client.get(f"https://httpbin.org/get?page={page}")
        print(response.status_code)
```

The adapter uses `HTTPClient.POOL_SIZE` to decide how many pools to cache
and how many connections to keep per pool. Enforce any concurrency limit
in the caller. A server may close a connection between requests.

Give each thread its own client. Snaffle has no thread-safety guarantee.
Keep clients separate for different identities too. A session can carry
cookies from one request to the next.

## Handle errors

Catch `HTTPClientError` for failures translated by `make_request`.

```python
from snaffle import HTTPClient, HTTPClientError, HTTPConnectionError, ResponseError

with HTTPClient() as client:
    try:
        response = client.get("https://httpbin.org/status/500")
    except ResponseError as error:
        # 4xx or 5xx. raise_for_status() fired. A transient status that was
        # retried and never recovered arrives here too, carrying the real code.
        print(f"Server said no: {error}")
    except HTTPConnectionError as error:
        # DNS failure, refused connection, a connect timeout, or a server that
        # went silent. Which timeouts land here depends on the method; the API
        # reference runs an example of each.
        print(f"Could not reach it: {error}")
    except HTTPClientError as error:
        # Anything else, such as too many redirects or a malformed URL.
        print(f"Request failed: {error}")
```

The translated error keeps the original exception on `__cause__`.

```python
except ResponseError as error:
    original = error.__cause__          # requests.exceptions.HTTPError
    status = original.response.status_code
```

When you read a streamed response yourself, handle errors from `requests`
in your read loop. An unsupported method raises `ValueError` before any
socket is opened.

```python
client.make_request("TRACE", url)  # ValueError: Unsupported HTTP method...
```

## Send bodies the CLI cannot

Every keyword argument passes straight through to
`requests.Session.request`, so every argument it accepts is available, with one
exception: `timeout` is set on the client (`HTTPClient(timeout=...)`), and
passing it to a call raises `TypeError`.

```python
with HTTPClient() as client:
    # JSON, which is what the CLI's -d flag sends
    client.post("https://httpbin.org/post", json={"key": "value"})

    # Form-encoded
    client.post("https://httpbin.org/post", data={"field": "value"})

    # Raw bytes with an explicit type
    client.post(
        "https://httpbin.org/post",
        data=b"\x00\x01\x02",
        headers={"Content-Type": "application/octet-stream"},
    )

    # Literal JSON null. Passing json=None would omit the body.
    client.post(
        "https://httpbin.org/post",
        data=b"null",
        headers={"Content-Type": "application/json"},
    )

    # File upload
    with open("report.pdf", "rb") as handle:
        client.post("https://httpbin.org/post", files={"file": handle})

    # Query parameters as a mapping
    client.get("https://httpbin.org/get", params={"q": "search term"})
```

## Tune timeouts and retries

Both are per-client, set at construction:

```python
# Disable adapter retries and redirects.
with HTTPClient(timeout=5, retries=1) as client:
    client.get(url, allow_redirects=False)

# Patient: 60 seconds, five attempts with exponential backoff.
with HTTPClient(timeout=60, retries=5) as client:
    client.get(url)
```

Both arguments must be positive. The timeout applies to connecting and to
waits between reads. Set a separate deadline in your application if the
entire operation must finish by a particular time.

The default adapter counts the initial attempt in `retries`. Each redirect
starts a new adapter call. See the [retry table](../reference/python-api.md#retry-behaviour)
for the effect of the method and the failure.

## One-shot uploads

Prefer bytes for a small upload or a seekable binary file for a large one.
Keep the contents stable until the call returns. If the body is an iterator
or a reader that cannot rewind, the default client can send it once.
It raises `HTTPClientError` if it needs to send the consumed stream again.

To handle a redirect yourself and avoid adapter retries, turn both off.

```python
from snaffle import HTTPClient

chunks = iter([b"first", b"second"])
with HTTPClient(retries=1) as client:
    response = client.put(url, data=chunks, allow_redirects=False)
    if response.is_redirect:
        raise RuntimeError("Check the upload destination before continuing")
```

Check the final URL with the service before sending a body. If you lose
the reply, check the operation's status before repeating it. Use the
service's idempotency key if it offers one. A session you supply has its
own [retry policy](../reference/python-api.md#passing-a-session).

## Change the defaults for a whole application

The tunable constants are class attributes, so subclassing overrides them:

```python
class PatientClient(HTTPClient):
    RETRY_STATUSES = HTTPClient.RETRY_STATUSES | {521}
    POOL_SIZE = 64
    MIN_SIZE_FOR_PROGRESS = 1024 * 1024  # bar from 1 MiB up
```

`RETRY_STATUSES` and `POOL_SIZE` are read while the session is built during
`__init__`, so overriding them on an existing instance has no effect.

## Log what is being sent

`verbose=True` prints the request and the response metadata to stdout:

```python
with HTTPClient(verbose=True) as client:
    client.get("https://httpbin.org/get")
```

```
[VERBOSE] Sending GET request to https://httpbin.org/get with {}
[VERBOSE] Received response with status 200 and headers {...}
```

This uses `print`, not the `logging` module. You cannot redirect it to a
logger short of capturing stdout. For structured logging, enable
`requests`/`urllib3` logging instead:

```python
import logging

logging.basicConfig(level=logging.DEBUG)
logging.getLogger("urllib3").setLevel(logging.DEBUG)
```

## Keep imports cheap

`import snaffle` does not import `requests`. The package resolves `HTTPClient`
on first attribute access (PEP 562), which keeps start-up fast for code paths
that may never make a request.

```python
import snaffle  # requests not imported

client = snaffle.HTTPClient()  # imported now
```

If you want the type without triggering the import, guard it:

```python
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from snaffle import HTTPClient
```

See [ADR 0002](../architecture/decisions/0002-lazy-imports-on-the-cli-help-path.md).
