# Python client

`verify.sh test` runs [the HTTPClient tests](../../../../tests/test_http_client.py).
To repeat one class after setup, use its full unittest name.

```bash
uv run --no-sync python -X dev -W error -m unittest tests.test_http_client.TestRetryAgainstRealServer
```

## What reaches a socket

- `TestRetryAgainstRealServer` counts GET and POST attempts on 503, checks
  a 404 and tracks connection reuse after errors.
- `TestReadTimeoutMidBody` checks the exception and request count when a
  download stalls. `TestServerChosenLocation` sends a redirect to a malformed
  host and checks the exception chain.
- `TestProgressAgainstRealServer` checks buffered and caller-owned streams.
  `TestProgressOnACompressedBody` and `TestProgressOnAChunkedBody` use a
  recording bar to check byte counts.
- `TestSpeedupsExtra` checks the encodings offered on the wire. The gate
  requires this test even though a plain unittest run can skip it.

## What runs without a socket

`TestRetryPolicy` checks the retry object. `TestRetryWithoutASocket` runs
urllib3's retry loop with a fake connection pool to count attempts and check
exception mapping. `TestInjectedSession` checks caller ownership.
`TestVerboseOutput` inspects prepared requests with a recording adapter.
The [CLI drive](http-cli.md) also checks redaction against a real server.
