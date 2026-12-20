---
name: verify-snaffle
description: Verify Snaffle's CLI and HTTPClient library with the local gate and real GET and POST requests on loopback. Use after changing src/, tests, packaging or the lockfile, or when you need evidence that the CLI still talks HTTP correctly.
---

# verify-snaffle

Snaffle is a short-lived CLI (`snaffle <METHOD> <url>`) and the importable
`HTTPClient`. Run from the repository root with a Python version CI tests.
The CLI drive starts its own HTTP server on 127.0.0.1. The server binds a
free port and reports it before the first request.

## Launch

```bash
.agents/skills/verify-snaffle/scripts/verify.sh doctor
```

Ready means the sync exited 0 and Python meets the project minimum.

## Doctor

`verify.sh doctor` checks uv, syncs `.venv` exactly as CI does and checks the
interpreter. Run it first whenever a result looks odd. `all` stops if it fails.

## Drive

```bash
.agents/skills/verify-snaffle/scripts/verify.sh test     # ruff, format, ty, unittest, changelog, build and installed wheel
.agents/skills/verify-snaffle/scripts/verify.sh cli      # help, GET 200, GET 404, verbose POST 201
.agents/skills/verify-snaffle/scripts/verify.sh all      # doctor, test, cli, cleanup
```

Use `all` locally. The CI matrix uses `ci` for the same checks except
the changelog, which has its own job with full Git history.

`cli` checks help, a GET whose body names the run, and the 404 error on
stdout. A verbose POST must send the JSON and both headers to the server
once. The CLI must redact the synthetic credential and keep the trace header
visible. See [HTTP CLI](features/http-cli.md) for the assertions.

`RESULT: PASS` means every check in the selected step passed without skips.
The test gate prints the name and reason for each skip. Skipping
`TestSpeedupsExtra` fails the gate. Other skips give `RESULT: PASS with SKIP`
when the remaining checks pass.

## Dependency checks

For a compatibility run, use `verify.sh lowest-direct` or `verify.sh highest`.
Each builds a wheel, resolves compatible binary packages in a temporary
environment and runs the full test suite. These steps need index access
unless the packages are cached. They leave the development environment
and lockfile alone. See [the gate notes](features/quality-gate.md).

## Evidence

Every step leaves `<name>.cmd`, `.stdout`, `.stderr` and `.exit` under
`/tmp/snaffle-verify/<run-id>/` (override with `VERIFY_RUN` or
`VERIFY_ARTIFACTS`), plus `server.log`, the served `www/` and the built
`dist/`. Use a fresh `VERIFY_ARTIFACTS` directory per run. Quote the
`RESULT:` line, the `Ran N tests` line and any `SKIP` lines.

All steps that build distributions stop before opening logs if `dist/` or
`build.json` already exists. Keep the old directory and choose a fresh one.
For `test`, `all` and `ci`, `build.json` identifies both artifacts and the
environment that tested the wheel. The CLI drive can still fail. Check the
final `RESULT:` line too.

The wheel check installs the built package with locked runtime dependencies.
It takes the public API tests and executable examples from the source archive
and compares them with the checkout before running them. See `wheel.stderr`
for test results and `wheel.stdout` for both help commands. The temporary
environment is removed.

The test step also fails on any `ResourceWarning` in the unittest output,
because `-W error` does not fail the run on an unclosed socket (see `AGENTS.md`).

## Replay

`replay.sh <sha> [guard ...]` checks out an older commit into a temporary
worktree, copies in today's `tests/test_guard_*.py` and `tests/_isolation.py`,
and runs each guard against that commit's own `src/`. It prints PASS or FAIL per
guard, with the first findings. A guard that FAILs on a commit that held a past
mistake shows the guard would have caught it. The exit status is 0 whenever the
replay ran.

```bash
.agents/skills/verify-snaffle/scripts/replay.sh 1e4c26c test_guard_public_modules
```

## Changelog

`changelog.sh [BASE [HEAD]]` fails when `src/snaffle/` differs from BASE (the
merge-base with `origin/main` by default) and the `## [Unreleased]` section of
`CHANGELOG.md` does not. A change no user can notice ends a commit message
between BASE and HEAD with the trailer `Changelog: none (<reason>)`. The test
step and CI's `changelog` job run it.

```bash
.agents/skills/verify-snaffle/scripts/changelog.sh 20d954d^ 20d954d  # FAIL: session= with no entry
```

## Cleanup

`cli` and `all` stop the server they started and wait for it to exit. The
launching shell keeps its child PID in memory and also runs cleanup on exit.
A separate `verify.sh cleanup` has no child to stop. It ignores old PID files
and leaves evidence in place.

## Feature map

See [features/README.md](features/README.md).
