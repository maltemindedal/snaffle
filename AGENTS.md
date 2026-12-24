# Snaffle

## Verify

Use a CI-supported Python from the root (set `UV_PYTHON=3.11` if needed).
Run `uv sync --locked --group dev --extra speedups` per worktree and after
dependency or interpreter changes. The shorter sync removes Brotli and
the required speedups tests skip.

- Focused check: `uv run --no-sync python -X dev -W error -m unittest tests.test_http_client.TestRetryPolicy`.
- Before a PR run `VERIFY_ARTIFACTS="$(mktemp -d)" .agents/skills/verify-snaffle/scripts/verify.sh all`
  with fresh output and `origin/main` history for the changelog check.
  See [verification](.agents/skills/verify-snaffle/SKILL.md) for the wheel and CLI checks.
- Prove each regression fails on unfixed code. Import `setUpModule` from
  `tests/_isolation.py`. Use loopback only. Exercise retries below
  `requests.Session.request` with a session, real local server or retry
  object. Use `with HTTPClient(...)`. A `ResourceWarning` can accompany
  a successful unittest result and still fail the gate.

## Public API and versions

- Protect `snaffle.__all__`, `ProgressBar` in `snaffle.http_client`, documented
  subclass overrides, CLI and verbose output, and exit codes. Breaking
  changes require a major version. Define names in their documented modules.
- Keep `requests` and `tqdm` lazy on import and CLI help. Update `__all__`,
  `TYPE_CHECKING`, `__getattr__` and the docstring together. Use absolute
  imports. Avoid `types-requests`, which shadows bundled annotations.
- Translate exceptions only in `HTTPClient.make_request` and chain the
  cause. Use `_terminal.for_stdout` for untrusted output, `_redacted()` for
  verbose arguments, `_shown_url()` and `_shown_error()` for credentials.
- Version in `pyproject.toml`, run `uv lock` and commit both files. Releases
  date the changelog section and open a fresh one on main. No tags or publishing.

## Docs

Before changing retries, imports, packaging or session ownership read
ADR 0001, 0002, 0003 or 0004 respectively in `docs/architecture/decisions/`.
See [architecture](docs/architecture/overview.md) before moving code.

- Put user-visible changes under `[Unreleased]`. For invisible source changes
  end a commit with `Changelog: none (<reason>)`. Tooling, docs and lock-only
  updates need no entry except advisory fixes. Document those under Security
  and check the dependency floor.
- Generate mirrored facts via `uv run --no-sync python -m tests.test_docs_sync --write`.
  Keep executable examples in the pages listed by `tests/test_docs.py`.
  Update methods, flags, `COMMANDS` and `EXAMPLES` together. Ruff checks
  Markdown Python fences. Pair project skills with relative Claude links.

## Prose

Use plain short sentences. Avoid em dashes, double hyphens as dashes,
"seam", "deliberately" and "surface" for an API. Use Google-style public
docstrings including dunders and `#:` for attributes.

Use imperative sentence-case subjects without a type prefix. End fixes,
docs and test subjects with their kind in parentheses, such as `(docs)`.
List exact checks, results and owner decisions in the PR. Inspect failed
jobs before attributing them to quota or platform issues.
