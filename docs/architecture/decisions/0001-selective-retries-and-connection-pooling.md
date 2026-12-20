# 1. Selective retries and a pooled session

- **Status:** Accepted
- **Date:** 2026-07-23 (shipped in 1.1.0)

## Context

The original client created a `requests` session per request and retried every
failure three times in a hand-written loop. Two consequences followed.

Every request paid a fresh TCP and TLS handshake, even when hitting the same
host repeatedly. Two hundred requests opened two hundred connections.

And every failure was retried regardless of whether retrying could help. A
`404` cost three round trips to arrive at the same answer it would have given
on the first. A `POST` that failed after reaching the server was re-sent, which
risks acting on the request twice.

## Decision

**Keep one pooled `requests.Session` for the client's lifetime.** An
`HTTPAdapter` with `pool_connections=16` and `pool_maxsize=16` is mounted on
both `http://` and `https://`.

**Move retries into that adapter** as a `urllib3.util.retry.Retry` with
`total=retries - 1`, `backoff_factor=0.3`, `respect_retry_after_header=True`,
and `raise_on_status=False`.

**Pass `HTTPClient.RETRY_STATUSES` as the adapter's status list.**
The [retry reference](../../reference/python-api.md#retry-after-and-other-errors)
covers urllib3's separate treatment of `Retry-After`.

**Accept urllib3's method asymmetry rather than flattening it.** urllib3
applies its idempotent-method filter to read errors and to retryable statuses,
but not to connection errors:

| Failure | `GET`, `HEAD`, `PUT`, `DELETE`, `OPTIONS` | `POST`, `PATCH` |
| --- | --- | --- | 
| Connection never established | retried | **retried** |
| Read failure waiting for response headers | retried | not retried |
| Retryable status | retried | not retried |

A request that never reached the server cannot have been acted on twice.
A read failure can come after the server acted. This is why the adapter
does not retry a `POST` on that failure.

**Update, 2026-12-20. Stop on ambiguous delivery.** The default adapter
sets `other=0`. urllib3 can classify a TLS failure after transmission as
`other`, outside the method filter. The client cannot infer from that
failure whether the server acted.

**Protect the prepared body.** A retry after a transient status sent an
empty `PUT` when the first attempt exhausted an iterator. The server could
accept that empty write. Check the body after the session has encoded JSON,
forms and multipart files. Bytes can be sent again. Let the transport rewind
files with a recorded starting position.

For other streams the default adapter wraps the body without buffering it.
urllib3 asks it to rewind before a retry. This is safe until reading starts.
After that, fail the rewind. Redirects go through the session separately.
If the session brings the same wrapper back to the adapter, stop before
sending another request. A [borrowed session](0004-inject-the-session.md)
retains its own policy.

**Stop streaming `GET` by default.** Streaming is enabled only when a progress
bar is being fed. A caller who passes `stream=True` explicitly takes
responsibility for reading or closing the response. Ownership passes to the
caller on return or through the cause of a `ResponseError`. Until then the
client must close an unread response if progress tracking or logging fails.

**Raise `DOWNLOAD_CHUNK_SIZE` from 8 KiB to 64 KiB.**

## Consequences

A client now owns an operating-system resource. It supports the context manager
protocol and has a `close()` method, and code that creates a client per request
holds sockets open until garbage collection. This is the one breaking change in
the decision, and it was released as a minor version because the previous
behaviour was still correct, only wasteful.

Retries now cost latency they did not before: exponential backoff adds roughly
half a second across the default three attempts for a request destined to fail.
That delay prevents repeated requests from hammering a server that is already
struggling.

Retries became untestable through the obvious mock. They happen inside the
adapter, below `Session.request`, so patching `requests.Session.request` cannot
observe them. An earlier revision asserted "a `POST` is never silently re-sent"
against such a mock and shipped a false claim in the README on the strength of
it. The project now tests retry behaviour against a real socket
(`TestRetryAgainstRealServer`) or against the `Retry` object directly
(`TestRetryPolicy`), and `CONTRIBUTING.md` records the trap.
[ADR 0004](0004-inject-the-session.md) adds a third option by passing a session
to the constructor. It supersedes this mitigation, though not the decision above.

`--progress` downloads hold a larger working set, from the bigger chunk size.

Measured improvements, on the commit that introduced this change:

| Scenario | Before | After |
| --- | --- | --- |
| Repeat HTTPS request to the same host | 24.5 ms | 6.2 ms |
| 100 sequential local GETs (per request) | 1.47 ms | 0.57 ms |
| TCP connections opened per 200 requests | 200 | 1 |
| Request returning a 404 | 4.78 ms | 0.60 ms |

> **TODO(verify):** these figures come from the 1.1.0 changelog entry
> (2026-07-23), measured against `https://example.com` as a median of six
> requests and against a local server. No benchmark script is committed, so
> they cannot be reproduced from the repository. Either commit the harness or
> treat the numbers as a historical record.

## Alternatives considered

**Buffer every upload.** This would make iterators repeatable at the cost
of holding an arbitrarily large body in memory. Refusing all iterators
up front would also break single uploads that never need a retry.

**Retry everything, as before.** Simple, and wrong for dead-end statuses. The
`404` case alone tripled latency for a class of request that is common.

**Retry nothing.** Would have removed the backoff latency but given up on
transient failures, which are exactly the case where a retry pays.

**Force idempotency filtering onto connection errors too**, so `POST` is never
retried under any circumstance. Rejected: it would make Snaffle less reliable
than urllib3's default for no safety gain, since a connection that was never
established carries no risk of duplicate processing.
