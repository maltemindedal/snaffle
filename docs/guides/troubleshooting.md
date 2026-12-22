# Troubleshooting

Symptoms and their causes, in rough order of how often they come up.

## `snaffle: command not found`

The console script is installed into the project environment, not onto your
`PATH`. Either run it through uv:

```bash
uv run snaffle HELP
```

or activate the environment first:

```bash
source .venv/bin/activate      # macOS, Linux
.venv\Scripts\Activate.ps1     # Windows PowerShell
snaffle HELP
```

If `uv run snaffle` also fails, the environment was never created. Run
`uv sync --group dev` from the repository root.

## `ModuleNotFoundError: No module named 'snaffle'`

Almost always a stale or missing environment. Re-sync:

```bash
uv sync --group dev
```

If it persists, check that you are in the right interpreter. `uv run python -c
"import snaffle; print(snaffle.__file__)"` should print a path under
`src/snaffle/`.

Note the package is named `snaffle`, all lowercase. `import Snaffle` and
`import PyFetch` are both wrong: the project was renamed in 3.0.0 and the
import package was lowercased in 2.0.0. See the [changelog](../../CHANGELOG.md).

If a stale `PyFetch.egg-info/` or `Snaffle.egg-info/` directory is lying around
from an older build, delete it. Leftover metadata from before the renames can
shadow the real install.

## `Error: Invalid JSON data`

`-d` takes a JSON document, parsed with `json.loads`. The usual causes:

- **Single quotes inside the document.** JSON requires double quotes:
  `'{"key": "value"}'`, not `"{'key': 'value'}"`.
- **A bare string.** `-d hello` is not JSON. `-d '"hello"'` is.
- **`NaN` or `Infinity`.** JSON has neither, but `json.tool` accepts both.
- **The shell ate the quotes.** On Windows `cmd.exe`, single quotes are not
  quoting characters. Use PowerShell, or escape for `cmd.exe`:
  `-d "{\"key\": \"value\"}"`.

Verify the document independently before blaming Snaffle:

```bash
echo '{"key": "value"}' | uv run python -m json.tool
```

## `Error: Invalid header format. Use 'Key: Value'.`

Each `-H` argument needs a name and a colon. Check for spaces inside the
name and for line breaks in pasted values. Spaces and tabs around the
colon are fine. Only the first colon splits the
[header](../reference/cli.md#-h---header), so
`-H "Referer: https://example.com"` keeps the URL intact.

Repeat the flag for multiple headers rather than comma-joining them:

```bash
uv run snaffle GET https://httpbin.org/headers -H "Accept: application/json" -H "X-Trace: 1"
```

## `Error: HTTP error occurred: 404 Client Error...`

Not a bug. Snaffle calls `raise_for_status()`, so any 4xx or 5xx is an error
and exits with a failure code ([exit codes](../reference/cli.md#exit-codes)).
The status, headers and body follow the message. The body often says what was
wrong with the request.

To inspect the body from Python, catch the exception:

```python
from snaffle import HTTPClient, ResponseError

with HTTPClient() as client:
    try:
        client.get(url)
    except ResponseError as error:
        print(error.__cause__.response.text)
```

## `Error: Failed to connect to ...`

DNS failure, a refused connection, an unreachable host, or a timeout while the
connection was still being established. A server that accepted the connection
and then stopped answering can end here too, depending on the method; the
[Python API reference](../reference/python-api.md#make_request) shows which.
Check the URL. The `-v` output shows the arguments and final exception.
It omits individual attempts and can include
[secrets](../reference/cli.md#security-notes).

A connection failure is retried for every method, including `POST`: a request
that never reached the server cannot have been acted on twice.

A server that kept returning a transient status until the retries ran out does
*not* land here. It ends as `Error: HTTP error occurred: 503 ...` because
the last response is reported rather than discarded. See the
[Python API reference](../reference/python-api.md#make_request).

## A request hangs, then fails

`snaffle GET --help` shows the default timeout. Lower it to fail faster:

```bash
uv run snaffle GET https://slow.example.com -t 5
```

The timeout applies to connecting and to waits between reads. A response
that keeps arriving slowly can take much longer. Retry delays and redirects
add time too. In Python you can
[disable retries and redirects](using-as-a-library.md#one-shot-uploads)
separately. Check the server's state before repeating a write.

The CLI has no limit for the whole request. A server can hold it for a long
time with redirects and `Retry-After`. In a script or a scheduled job, set the
limit from outside. Where the system has a `timeout` command, this stops the
request after two minutes:

```bash
timeout 120 uv run snaffle GET https://slow.example.com
```

A stopped write may still have reached the server.

## `--progress` shows no bar

Three possibilities:

1. The response is smaller than the size `snaffle GET --help` names
   (`HTTPClient.MIN_SIZE_FOR_PROGRESS`).
2. The server sent no `Content-Length` header, so the total reads as `0`.
3. stderr is redirected. `tqdm` writes there, not to stdout.

The download completes either way.

## `--progress` is rejected

```
error: unrecognized arguments: --progress
```

Only the commands whose `--help` lists `--progress` accept it.

## Retries do not happen in my test

If you mocked `requests.Session.request`, they cannot. That mock sits *above*
the adapter where urllib3's retry logic lives, so it never observes a retry.
An earlier revision of this project shipped a false claim about `POST` retry
behaviour on exactly that mistake.

Substitute the transport at the client's interface instead: pass a session,
`HTTPClient(session=...)`, with your own adapter mounted on it. The adapter and
its retry loop stay in place, so retries happen and can be counted. Failing
that, test against a real socket (`TestRetryAgainstRealServer` in
`tests/test_http_client.py`) or assert on `urllib3.util.retry.Retry` directly.
See the [contributing notes](../../CONTRIBUTING.md#testing-notes) and
[Passing a session](../reference/python-api.md#passing-a-session).
