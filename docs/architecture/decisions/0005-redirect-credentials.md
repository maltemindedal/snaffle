# 5. Redirect credentials

- **Status:** Accepted
- **Date:** 2026-12-20

## Context

Requests copies custom headers when following a redirect. A loopback check
sent a synthetic `X-Api-Key` to a second port and repeated it on a retry.
Verbose request output also included the key.

## Decision

Redact that request header in verbose output for every client. In sessions
Snaffle owns, use the Requests `rebuild_auth` hook to remove the header
from the copied request when the scheme, host or effective port changes.
Keep Requests in charge of its existing authentication and cookie rules,
with one exception: an `Authorization` header from the caller wins over
`~/.netrc`, on the first request and on redirects that keep the header.
The session sees each hop before the adapter starts any retries. Removing
the key there also keeps it out of retries at the new origin.

See [RFC 9110 section 15.4](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.4)
for guidance on forwarding request fields. Keep an injected
session's policy intact under [ADR 0004](0004-inject-the-session.md).
Expose the existing `allow_redirects=False` option as `--no-redirects`.

## Consequences

Callers that need the key at another origin must authorize that request
separately. Other custom headers and replayable bodies can still travel
with redirects. The opt-out stops the follow-up request. Requests may
still read the redirect response. Neither setting validates the first URL.

## Alternatives considered

Disabling redirects by default would change existing commands. Dropping
all custom headers would lose useful fields such as request tracing IDs.
Redacting logs alone would still send the key to the second origin.
