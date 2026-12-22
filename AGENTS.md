# AGENTS.md

Snaffle is a command-line HTTP client and the importable `HTTPClient` behind
it, a thin layer over `requests` and urllib3. A change here usually protects the
retry contract, the exception mapping, the lazy imports, the typed public API,
or the defences against a hostile server (terminal escaping, redaction).

## Commands

Run everything from the repository root through uv. Use a Python version CI
tests (see Gotchas). Sync once per worktree and again when `pyproject.toml`,
`uv.lock` or the interpreter changes, or if you recreate `.venv`.

```bash
uv sync --locked --group dev --extra speedups
```

The README's shorter `uv sync --group dev` uninstalls Brotli, and
`TestSpeedupsExtra` then skips in plain unittest runs. The local gate fails
on that skip.

Between edits, reuse that environment with `uv run --no-sync`. Run the affected
test class or method. Save the build for the final check.

```bash
uv run --no-sync python -X dev -W error -m unittest tests.test_http_client.TestRetryPolicy
uv run --no-sync python -X dev -W error -m unittest tests.test_http_client.TestRetryWithoutASocket.test_post_is_retried_when_the_connection_never_opens
```

For a one-off check in a disposable worktree, add `-B` to stop the test runner
from writing `.pyc` files. Child processes can still write them. Leave `-B` out
between edits so Python can cache bytecode for the next run.

```bash
uv run --no-sync python -B -X dev -W error -m unittest tests.test_http_client.TestRetryPolicy
```

Before a PR, run the full gate once. `verify.sh all` includes the locked sync,
Ruff lint and format checks, ty, the full `unittest` suite with `-X dev -W error`,
the changelog check against the merge-base with `origin/main`, `uv build` and
the wheel check for `snaffle/py.typed`. It tests the installed wheel outside
the checkout with runtime dependencies. It also runs GET and verbose POST
against a local server and keeps evidence (see
`.agents/skills/verify-snaffle/SKILL.md`).

```bash
artifacts=$(mktemp -d) &&
  VERIFY_ARTIFACTS="$artifacts" .agents/skills/verify-snaffle/scripts/verify.sh all
```

Skills live in `.agents/skills/<name>/`, which Codex and other agents read.
Claude Code reads only `.claude/skills/`, so each skill also has a relative
symlink there: `.claude/skills/<name>` -> `../../.agents/skills/<name>`. A new
skill needs both.

The runner is `unittest` and the only type checker is `ty`; `pytest` and `mypy`
are not installed. Keep `types-requests` out too: requests 2.34 ships its own
annotations, and the stubs, frozen at 2.33, would shadow them.

## Rules

Each rule and what fails when it is broken. A check names the fix in its own
error, so a rule a check enforces is stated here in one line. "Review only"
marks a judgement call that nothing fails on: read those before the change.

Tests:

| Rule | Enforced by |
| --- | --- |
| Every fix ships a test that fails without it. Run the new test against the unfixed code before committing: several earlier tests passed either way. | Review only. `.agents/skills/verify-snaffle/scripts/replay.sh <sha>` runs today's guards against an older commit. |
| Test retries below `requests.Session.request`: pass a session (`TestRetryWithoutASocket`), use a real server (`TestRetryAgainstRealServer`) or check the `Retry` object (`TestRetryPolicy`). | `tests/test_guard_no_session_patch.py` |
| Every test module imports `setUpModule` from `tests/_isolation.py`, so proxy and `TQDM_*` settings on the machine cannot reach a test. | `tests/test_guard_isolation.py` |
| Tests talk only to loopback. | Review only |
| Open clients in tests with `with HTTPClient(...)`. | The local gate and CI fail on a `ResourceWarning` line. |

Code:

| Rule | Enforced by |
| --- | --- |
| `import snaffle` and the CLI help path do not load `requests`. | `test_import_does_not_pull_in_requests` in `tests/test_init.py`, `test_help_path_does_not_import_requests` in `tests/test_cli.py` |
| Nor do they load `tqdm`. Annotate with a `TYPE_CHECKING` import and import at call time with a comment citing ADR 0002, as `cli.py` and `_download.py` do. | The same import tests check `tqdm`. |
| Translate `requests` and urllib3 exceptions in `HTTPClient.make_request` only, with `raise ... from e`. | Review only |
| Send server-chosen text and the caller's URL bound for stdout through `_terminal.for_stdout`, and request arguments printed by `--verbose` through `_redacted()`. | Review only |
| Show a URL through `_shown_url()` and the text of a caught exception through `_shown_error()`, so neither reveals a password. | `TestUrlCredentials` in `tests/test_http_client.py` |
| Every public module, class and function, dunders included, has a Google-style docstring (`Args:`, `Returns:`, types in parentheses); attributes get `#:` comments. | Review only (ruff's `D` rules are off) |
| First-party imports are absolute: `from snaffle.exceptions import ...`. | Review only |
| Fix lint and type findings instead of suppressing them. An unavoidable suppression names one rule: `# ty: ignore[<rule>]` or `# noqa: <code>`. | `ruff check` (`PGH004` for a bare `# noqa`). A bare `# ty: ignore` is review only. |
| Leave platform defaults implicit. PR #25 removed a Dependabot `cooldown` that only restated the default. | Review only |

Public API and versions:

| Rule | Enforced by |
| --- | --- |
| Public means the names in `snaffle.__all__`, `ProgressBar` from `snaffle.http_client`, documented class constants and attributes (users override them in subclasses), the `[VERBOSE]` line format, CLI output, and exit codes. Breaking any of it is a major version. | Review only |
| Define each public name in its documented module. | `tests/test_guard_public_modules.py` |
| A lazy public name is in `__all__`, the `TYPE_CHECKING` block, `__getattr__` and the docstring list in `src/snaffle/__init__.py`. | `tests/test_guard_init_lists.py` |
| The defaults the CLI help states are the client's. | `test_the_default_timeout_is_the_clients`, `test_the_stated_progress_threshold_is_the_clients` in `tests/test_cli.py` |
| The version lives only in `pyproject.toml`. A release bumps it, runs `uv lock`, and dates the `CHANGELOG.md` `[Unreleased]` section below a fresh empty one. `main` is the only channel: there are no tags or published packages. | Review only. `uv sync --locked` fails on a stale `uv.lock`. |

Docs and changelog:

| Rule | Enforced by |
| --- | --- |
| Docs keep reasons, decisions and how-to. They do not copy by hand what the code states (a count, a constant's value, a default, a status list, a method list or `--help` output). Name the code (`HTTPClient.RETRY_STATUSES`), or add a block to `BLOCKS` in `tests/test_docs_sync.py` and run `uv run python -m tests.test_docs_sync --write`. | `tests/test_docs_sync.py` for the generated blocks. A copy outside them is review only. |
| A behaviour claim that must stay in prose is a `console` or `pycon` block on a page in `PAGES` in `tests/test_docs.py`. | `tests/test_docs.py` |
| A user-visible change gets a full paragraph under `## [Unreleased]` in `CHANGELOG.md`, in `### Security`, `Fixed`, `Changed`, `Added` or `Removed`, saying what changes for the user. Tooling, CI, test, docs and lock-only changes get none, with one exception: a lock change that fixes a published advisory gets a `### Security` entry and a check that the matching floor in `pyproject.toml`, if there is one, excludes the affected versions. | `.agents/skills/verify-snaffle/scripts/changelog.sh` (in `verify.sh test` and CI's `changelog` job) when `src/snaffle/` changes. A change no user can notice ends a commit message with `Changelog: none (<reason>)`. The lock exception is review only. |
| A retry or exception change updates the tests that pin it, and ADR 0001 when the decision itself changes. | `TestRetryPolicy`, `TestRetryWithoutASocket`, the `pycon` examples and the generated retry table in `docs/reference/python-api.md` |
| A new HTTP method or CLI flag: `HTTPClient.ALLOWED_METHODS` and a verb method, or the argument and its help text in `cli.py`, plus `COMMANDS` and `EXAMPLES`. `docs/reference/cli.md` changes by hand only for behaviour the help text cannot say. | `tests/test_docs_sync.py` for the commands, flags and method tables. The rest is review only. |
| A change to the supported Python range updates the CI matrix, `requires-python`, classifiers and ruff `target-version`, plus the mentions in `README.md`, `CONTRIBUTING.md` and `docs/getting-started.md`. | Review only |
| A new file under `docs/` gets a row in `docs/README.md`. | Review only |

Prose in docs, docstrings, comments and commits (the owner rewrote 27 files of
agent prose to get it):

| Rule | Enforced by |
| --- | --- |
| No em dash (or ` -- ` standing in for one), "seam", "deliberately", or "surface" for an API. | `tests/test_guard_prose.py` |
| Short declarative sentences in plain words. Wrap Markdown prose at about 80 columns. | Review only |
| Commit subjects are imperative and sentence case, with no `feat:`-style prefix. A fix, docs or tests commit ends with its kind in parentheses: `(bug fix)`, `(security fix)`, `(review fix)`, `(docs)`, `(tests)`. | Review only |
| PR bodies give the exact verification commands with their results, and name any judgement call (such as whether a change is breaking) for the owner. | Review only |

## Gotchas

- `ruff format --check .` covers Markdown too, this file and `.agents/skills/`
  included, so a badly formatted Python code block in any `.md` file fails CI.
- Python is not pinned. uv can pick a newer interpreter than CI tests.
  Set `UV_PYTHON=3.11` for the sync and gate on such a host. In console
  examples, allow for argparse suggestions after an invalid choice.
- Commit `uv.lock` with any version or dependency change in `pyproject.toml`,
  made by `uv lock`. A plain `uv run` rewrites the lock silently, and CI's
  `uv sync --locked` fails on every leg when it is stale.
- An unclosed socket can print an `Exception ignored` line naming
  `ResourceWarning` while `unittest` still reports `OK` under `-W error`.
  Open clients in tests with `with HTTPClient(...)`. The local gate and CI check
  the output for that warning.
- The `github-advanced-security` check fails for platform reasons (model
  support, quota) that no repository change fixes. Say so in the PR.

## Docs

Before changing any of these, read its decision record in
`docs/architecture/decisions/` (a new decision gets a record in the same shape):

- Retries, backoff, retried statuses, pooling or streaming: ADR 0001.
- Imports in `__init__.py`, `cli.py`, `_terminal.py`, `exceptions.py`: ADR 0002.
- Module names, packaging or entry points: ADR 0003.
- `HTTPClient.__init__`, `close()` or who owns the session: ADR 0004.

Before adding a feature or moving code between modules, read
`docs/architecture/overview.md` for module responsibilities and non-goals.
