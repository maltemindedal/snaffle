# Pre-PR gate and wheel

## Sub-features

- `ruff check`, `ruff format --check` (Markdown included), `ty check`, `unittest` under `-X dev -W error`, `uv build`, and the wheel's `snaffle/py.typed`.

## How to get to it (user POV)

A contributor runs the gate in `AGENTS.md`. The
[CI matrix](../../../../.github/workflows/ci.yml) runs it on each tested Python.

## Driving it with verify.sh

`verify.sh test` reuses the environment from `doctor`. It also runs the
changelog check against the merge-base with `origin/main`. Every step must
exit 0, unittest must print `OK` with no `ResourceWarning`, and the wheel
must list `snaffle/py.typed`. The matrix uses `verify.sh ci` and runs the
changelog check in a separate job.

[wheel.sh](../scripts/wheel.sh) takes the wheel and source archive from
the same build. It checks the archived test helpers, public API tests,
executable examples and lockfile against the checkout. It runs those tests
and both CLI help commands outside the checkout with only the wheel and
locked runtime dependencies installed. Inspect `wheel.stderr` and
`wheel.stdout` if this fails.

Before the temporary environment closes, [record.py](../scripts/record.py)
writes `build.json` beside `dist/`. It records the current commit, local tags
on that commit, whether Git sees changes, Python and uv versions, the packages
installed for the wheel checks and the SHA-256 digest of each distribution.

[The local runner](../../../../tests/_verify.py) reports skipped test names
and reasons in `unittest.stderr`. If `TestSpeedupsExtra` skips, the gate fails
even when unittest prints `OK`. Run `verify.sh doctor` to restore the extra.
Other skips leave a successful run marked `PASS with SKIP`.

## Scheduled checks

The [compatibility workflow](../../../../.github/workflows/compatibility.yml)
keeps changing dependencies and the advisory service out of the PR gate.
`verify.sh lowest-direct` and `verify.sh highest` use the same test, skip and
resource checks as the locked suite. Inspect `unittest.stdout` for installed
versions and `unittest.stderr` for resolution errors and test results. These
runs do not produce a release record.

## Gotchas

- The locked gate uses `.venv`. The CI matrix covers the supported Python versions.
