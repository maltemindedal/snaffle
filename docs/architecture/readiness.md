# Engineering readiness review

Reviewed on 2026-12-20 against [`b505c9d`](https://github.com/maltemindedal/snaffle/tree/b505c9d).
This page records findings and proposed work. For current behaviour see the
[CLI](../reference/cli.md) and [Python API](../reference/python-api.md).

**Follow-up.** The [changelog](../../CHANGELOG.md#unreleased) records the
transport update, upload safeguards and CLI input fixes. The observations
below describe the reviewed commit.

## Release decision at the time of review

Continue development. Ship a transport security update first. Hold broader
release work until a retried upload cannot silently change its contents.

Keep the synchronous Python client. Callers use `requests.Response`, inject
`requests.Session` and override class attributes. A transport replacement
would change those contracts. Revisit that cost if a concrete workload
requires asynchronous I/O or HTTP/2. Keep the [module boundaries](overview.md)
and the existing uv, Ruff, ty and unittest toolchain.

## Findings in priority order

### Immediate security update

The reviewed lockfile installed urllib3 2.8.0. Upstream published
[security fixes in 2.8.1](https://github.com/urllib3/urllib3/releases/tag/2.8.1).
The [security notice](../../SECURITY.md#transport-security) covers response
reading. The dependency audit returned no findings during the review. Check
upstream advisories even when the automated check passes.

Raise the runtime floor as well as updating the lock. A wheel installation
resolves dependencies from its metadata. Record the security impact in the
changelog. Verify the supported Python matrix and install the wheel in a
clean environment before releasing.

### High risk for writes

A loopback server answered the first `PUT` with 503 and the second with 200.
The client returned success in both runs below.

| Body supplied to the client | First body received | Second body received |
| --- | --- | --- |
| Bytes | `hello` | `hello` |
| Iterator over the same bytes | `hello` | Empty |

The same result occurred with the patched transport. Compare body bytes on
every attempt. An idempotent method alone cannot make a body repeatable.
Keep [single-send uploads](../guides/using-as-a-library.md#one-shot-uploads)
available. Decide how to handle non-repeatable inputs before changing which
calls the library accepts. A breaking change needs a major release.

A separate loopback check saw method-preserving redirects send writes again
with adapter retries disabled. Keep redirect decisions separate from retry
decisions. An injected session brings its own policy under
[ADR 0004](decisions/0004-inject-the-session.md).

### High risk for unattended requests

Treat the destination, redirects, credentials and output as separate trust
boundaries. Until a caller can enforce allowed destinations, avoid fetching
arbitrary URLs from a privileged network. Use synthetic credentials in tests.
Check both output streams and the headers received at each destination.

**Follow-up.** The CLI now supports
[`--no-redirects`](../reference/cli.md#--no-redirects). `TestRedirects`
checks delivery and redaction across two loopback origins, including a
retry at the second origin. The caller still chooses the first URL.

A read timeout cannot enforce a deadline for the whole operation.
[Limiting the final body](../guides/downloading-large-files.md#limit-how-much-you-read)
also leaves earlier reads outside the limit. Before promising a resource
bound, account for redirects, retries, error bodies, decoding and rendering.

**Follow-up.** For RES-002 and RES-003, `TestProgressAgainstRealServer`
keeps the response alive and checks the socket after an interrupt or a
failed verbose write. `TestBufferInto` and `TestRelease` check that a second
failure during cleanup preserves the original read error or HTTP status.

### CLI correctness

The reviewed CLI dropped a literal JSON null. The
[JSON input example](../reference/cli.md#-d---data) shows the fix.
Use `TestJSONInput` in `tests/test_main.py` as a reference for CLI changes.
It runs the installed command against a loopback server and compares body
bytes, content types, request count and exit status.

## Proposed acceptance checks

Keep expected outcomes independent of the code that generates the reference
tables. Start with unittest cases keyed by the IDs below. Move repeated
cases into data files only when several tests need the same inputs.

| ID | Evidence to require |
| --- | --- |
| CLI-001 | Literal null arrives as JSON. Omitted data sends no body. |
| CLI-002 | Invalid CLI input sends no request. |
| HTTP-001 | An unsupported method fails before network activity. |
| HTTP-002 | Per adapter call, attempts stay within budget. Count redirects separately. |
| HTTP-003 | An ambiguous transport failure cannot silently repeat a non-idempotent write. |
| HTTP-004 | Each automatic replay carries equivalent bytes or stops before sending a different body. |
| HTTP-005 | Record attempts and redirect destinations separately. |
| HTTP-006 | A final status error preserves the response and original exception. |
| RES-001 | The client closes its own session and leaves a borrowed session open. |
| RES-002 | Every unread response has an owner. An explicit stream remains the caller's responsibility. |
| RES-003 | An internal read failure releases resources. |
| SEC-001 | Protected request credentials reach the intended fixture and stay out of diagnostics. |
| SEC-002 | Terminal output escapes server-selected control sequences. Piped output preserves the documented format. |
| API-001 | The installed wheel exposes public names at their documented import paths. |
| PERF-001 | Import, help and argument errors leave both `requests` and `tqdm` unloaded. |

For changes to retries, vary method, failure phase, status, `Retry-After`,
body type and budget. Record destinations, attempts, bytes and exceptions.
Use `TestRetryWithoutASocket` for connection failures and a real loopback
server for delivery. Run a regression test against the unfixed code before
changing the implementation. Review any change to an expected outcome
separately from regenerated tables.

## Evidence and limits

The [baseline CI run](https://github.com/maltemindedal/snaffle/actions/runs/49538989474)
and local [verification gate](../../CONTRIBUTING.md#before-opening-a-pull-request)
passed. On Python 3.11 the suite also passed against the installed wheel
with urllib3 2.8.1. That experiment covered one interpreter. A focused run
with Requests 2.33.1 skipped the leading-slash check.

**Follow-up.** Running the check without the skip showed that the old
minimum changed the request path. It also let a similar domain name bypass
the proxy. The wheel now requires the same Requests minimum as development.
[Check both behaviours](../../CONTRIBUTING.md#minimum-runtime-dependencies)
when changing that minimum.

A bounded comparison varied the method, attempt budget and failure category.
Setting `other=0` on a temporary retry policy removed retries of the synthetic
unclassified error. The [413 case](../reference/python-api.md#retry-after-and-other-errors)
remained. This checks adapter decisions under those inputs. It cannot prove
that a server performed a write exactly once.

An independent source review identified the replay and redirect risks.
The loopback checks confirmed them. The review also identified a limit of
a redirect opt-out. It can stop the next outbound request while the session
still reads the redirect response.

## Verification and distribution

Snaffle is open source. Users install it from a checkout. The project builds
packages locally and in CI for verification and has no plans to publish them.

- **Each pull request.** The [CI matrix](../../.github/workflows/ci.yml)
  uses the local gate's skip and resource checks. It tests the installed
  wheel outside the checkout. Plan retirement of Python 3.10 under the
  [upstream support schedule](https://devguide.python.org/versions/).
- **Scheduled checks.** The [compatibility workflow](../../.github/workflows/compatibility.yml)
  compares minimum and recent dependencies, audits the lockfile and runs
  platform smoke tests. Review upstream advisories as well. Keep ordinary
  development on the lockfile with loopback fixtures.
- **Before release.** Verify the final wheel and
  [run the packaged tests](../../CONTRIBUTING.md#testing-a-source-archive)
  from the unpacked source archive. Keep the
  [build record](../../CONTRIBUTING.md#keeping-release-evidence) with the
  verified artifacts. Identify a known good revision that includes required
  security fixes for recovery.
- **If bundling dependencies.** Review their licenses and include the
  required notices. The current build declares dependencies for the
  installer to fetch separately.

### License history

Snaffle's original code and documentation had one author, Malte Mindedal.
The project switched to [MIT](../../LICENSE) in
[commit `b99dfa3`](https://github.com/maltemindedal/snaffle/commit/b99dfa3f58a3a0bfbea1fa09f6081d8682f9b847).
The version was 3.0.0 on both sides of that change. Check the license in
the revision you use. Earlier
copies offered under [Apache-2.0](https://github.com/maltemindedal/snaffle/blob/00b0f2080b031eee73a6b03c5c25ec89fd852cf3/LICENSE)
remain available under those terms.

The [code of conduct](../../CODE_OF_CONDUCT.md#attribution) has its own
license. The [third-party notices](../../THIRD_PARTY_NOTICES.md) cover
tools removed from the checkout.
