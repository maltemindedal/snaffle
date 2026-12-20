# Contributing to Snaffle

Documentation lives in [`docs/`](docs/README.md); the
[architecture overview](docs/architecture/overview.md) and the
[decision records](docs/architecture/decisions/) explain why the code is shaped
the way it is.

Everyone taking part in the project follows the
[code of conduct](CODE_OF_CONDUCT.md).

Submit code and documentation you have the right to share under the
[MIT License](LICENSE). If you include third-party material, identify its
source and license in the pull request and keep the required notices.
Changes to the [code of conduct](CODE_OF_CONDUCT.md#attribution) stay under
CC BY-SA 4.0.

## Project layout

```
src/snaffle/        The package. src-layout, so tests run against the
                    installed distribution rather than the working directory.
  __init__.py       Public API. Resolves HTTPClient and __version__ lazily
                    (PEP 562).
  __main__.py       `python -m snaffle` and the `snaffle` console script.
  cli.py            Argument parsing and response rendering.
  http_client.py    The HTTP client, session pooling, and retry policy.
  _download.py      Private. The progress-bar download: whether to drain a
                    body, the size threshold, and the buffering.
  _terminal.py      Private. Escapes control characters in server-chosen text
                    when stdout is a terminal.
  exceptions.py     Exception hierarchy.
  py.typed          PEP 561 marker.
tests/              One test module per source module: test_<module>.py.
                    Dunder and private modules drop the underscores, so
                    `__init__.py` is covered by `test_init.py`, `__main__.py`
                    by `test_main.py`, and `_download.py` by
                    `test_download.py`.
```

Conventions:

- Package and module names are short and all-lowercase (PEP 8). The import
  package is `snaffle`; there is no `Snaffle`.
- Every public module, class, and function has a docstring, including
  dunder methods such as `__enter__` and `__exit__`.
- The version is declared once, in `pyproject.toml`. `snaffle.__version__`
  reads it back from the installed distribution's metadata; do not hard-code
  it in a second place.
- Imports of first-party code are absolute (`from snaffle.exceptions import ...`),
  never relative.
- Anything that would import `requests` at module scope should be deferred, so
  that the CLI's help paths stay fast. `tests/test_cli.py` guards this.

## Getting set up

Use Python 3.11 or a newer version in the [CI matrix](.github/workflows/ci.yml).
If your environment still uses Python 3.10, set `UV_PYTHON=3.11` when you
sync. Work on concurrent changes in separate worktrees with their own
environments.

```bash
uv sync --locked --group dev --extra speedups
```

Repeat the sync after changing the interpreter or dependency files. Between
edits, run the affected tests in the same environment. For example, to check
the retry policy and what a server receives, run

```bash
uv run --no-sync python -X dev -W error -m unittest \
  tests.test_http_client.TestRetryPolicy \
  tests.test_http_client.TestRetryAgainstRealServer
```

## Before opening a pull request

From the repository root, run the [full gate](.agents/skills/verify-snaffle/SKILL.md)
with a fresh directory for evidence.

```bash
artifacts=$(mktemp -d) &&
  VERIFY_ARTIFACTS="$artifacts" .agents/skills/verify-snaffle/scripts/verify.sh all
```

Include the command, result, test summary and any skips in the pull request.
The gate checks the locked environment, lint, formatting, types, tests,
changelog and distribution. It drives the CLI against a loopback server.
It installs the wheel in a fresh environment and checks both entry points.
The public API tests and executable examples run from the source archive
outside the checkout. This catches missing test helpers and documentation.

Plain `unittest` can report success when Python prints a `ResourceWarning`
during cleanup. Both the local gate and CI fail on that warning or a
skipped speedups test. Other skips are reported with their reasons.
CI uses `verify.sh ci` on each Python version. A separate job checks the
changelog with full Git history.

Run `uv lock` after changing dependencies in `pyproject.toml`. Review and
commit the lockfile with the change. To apply formatting, run
`uv run --no-sync ruff format .`. This also covers Python blocks in Markdown.

### Keeping release evidence

Use a fresh artifacts directory for each build. The gate refuses to replace
an existing `dist/` or `build.json`. Keep both with the final verification
result. Before release, check the following in `build.json`:

- `commit` is the release revision, `dirty` is false and `tags` includes the
  intended tag. A shallow checkout can lack tags. Verify from a clean
  checkout with the release tag available.
- `packages` lists the versions in the wheel test environment. Keep the
  lockfile for the development tools and optional codecs.
- `sha256` matches the files being distributed. Rebuilding can change the
  digests. Verify the actual files you intend to ship.

The record describes the checkout at verification time. It does not sign
the files or prove that the entire gate passed.

### Testing a source archive

From the root of an unpacked source archive, run the packaged tests with
the included lockfile.

```bash
uv sync --locked --group dev --extra speedups
uv run --no-sync python -X dev -W error -m tests._verify discover tests
```

The prose guard needs the Git index. The verification script tests need
the scripts in the checkout. Both still run in the full gate.

### Minimum runtime dependencies

The lock can hide a runtime requirement that is too low. Compare the minimum
direct dependencies and the latest compatible versions in fresh environments.
Both commands build and test the wheel with the optional codecs.

```bash
UV_PYTHON=3.11 .agents/skills/verify-snaffle/scripts/verify.sh lowest-direct
UV_PYTHON=3.11 .agents/skills/verify-snaffle/scripts/verify.sh highest
```

Both checks require compatible wheels for the selected interpreter and
platform. [uv's lowest-direct strategy](https://docs.astral.sh/uv/concepts/resolution/#resolution-strategy)
still selects recent transitive dependencies. Check the printed versions
before drawing conclusions about a specific minimum.

The [compatibility workflow](.github/workflows/compatibility.yml) runs weekly
and on manual dispatch. It also runs locked smoke tests on macOS and Windows
and checks the lockfile with `uv audit --locked`. The pinned uv marks that
command experimental. Review upstream advisories even if the audit passes.

## Testing notes

Type checking is `ty` with every rule at error level (`[tool.ty.rules]
all = "error"` in `pyproject.toml`), over both `src/` and `tests/`.

No test patches `requests.Session.request`, and
`tests/test_guard_no_session_patch.py` fails the build when one does. That mock
sits *above* the adapter where urllib3's retry logic lives, so it cannot
observe retries. An earlier revision shipped a false claim about `POST` retry
behaviour on exactly that mistake. Three ways to test without it:

- Pass a session: `HTTPClient(session=...)` substitutes the transport at the
  client's own interface rather than below it, so the adapter and its retry
  loop stay in place. `TestRetryWithoutASocket` mounts an adapter over a pool
  that fails every connection attempt and counts them, with no socket opened.
- `TestRetryAgainstRealServer` counts requests arriving at a real socket.
- `TestRetryPolicy` checks `urllib3.util.retry.Retry` directly.

A session passed to the constructor is used as it arrives: `retries` does not
apply to it, and the client does not close it. See
[ADR 0004](docs/architecture/decisions/0004-inject-the-session.md).

## Changelog

User-visible changes go in `CHANGELOG.md` under an `Unreleased` heading,
following Keep a Changelog. The project follows semantic versioning; the import
package name is part of the public API, so renaming it is a major bump.
