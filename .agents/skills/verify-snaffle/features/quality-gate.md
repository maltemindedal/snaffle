# Pre-PR gate and wheel

## Sub-features

- `ruff check`, `ruff format --check` (Markdown included), `ty check`, `unittest` under `-X dev -W error`, `uv build`, and the wheel's `snaffle/py.typed`.

## How to get to it (user POV)

A contributor runs the gate in `AGENTS.md`; CI runs it on Python 3.10 to 3.14.

## Driving it with verify.sh

`verify.sh test` reuses the environment from `doctor`. It also runs the
changelog check against the merge-base with `origin/main`. Every step must
exit 0, unittest must print `OK` with no `ResourceWarning`, and the wheel
must list `snaffle/py.typed`. The gate inspects the wheel contents without
installing it.

[The local runner](../../../../tests/_verify.py) reports skipped test names
and reasons in `unittest.stderr`. If `TestSpeedupsExtra` skips, the gate fails
even when unittest prints `OK`. Run `verify.sh doctor` to restore the extra.
Other skips leave a successful run marked `PASS with SKIP`.

## Gotchas

- Only the `.venv` interpreter runs locally; CI covers the other Python versions.
