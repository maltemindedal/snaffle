# HTTP CLI

## What the real console script checks

`verify.sh cli` runs each command in its own process. It bypasses proxies
for 127.0.0.1 and ignores the user's netrc file during the drive.

- `--help` exits 0 and lists GET.
- `GET /hello.txt` exits 0 and prints status 200 and the run's body line.
- `GET /missing` exits 1 and prints the 404 error on stdout. The server
  log must show both GET requests.
- `POST /items` sends JSON with `-d` and two headers with repeated `-H`.
  [The server](../scripts/server.py) checks the decoded body, content type,
  synthetic bearer credential and trace header before returning 201.
  Exactly one POST must reach it. The CLI must exit 0 and print the status
  and created flag. Its verbose request line must show `<redacted>` for
  Authorization and keep X-Trace visible. Neither output stream may contain
  the synthetic token. The recorded command includes the test input.

## Check proxy isolation

`TestCLIDrive` in `tests/test_verify.py` runs the drive with a dead proxy
and no inherited bypass. To repeat it from the shell, run the following.

```bash
HTTP_PROXY=http://127.0.0.1:1 http_proxy=http://127.0.0.1:1 NO_PROXY= no_proxy= \
  .agents/skills/verify-snaffle/scripts/verify.sh cli
```

## Limits

The drive uses plain HTTP. It does not exercise TLS, other verbs, progress,
redirects or retries. `tests/test_cli.py` checks terminal escaping with a
fake terminal and mocked responses. `tests/test_main.py` runs
`python -m snaffle` against loopback to check stdout encoding.
See [Python client](http-client.md) for the library checks.
