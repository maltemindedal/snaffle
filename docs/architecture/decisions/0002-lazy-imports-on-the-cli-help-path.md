# 2. Lazy imports on the CLI help path

- **Status:** Accepted
- **Date:** 2026-07-23 (shipped in 1.1.0)

## Context

Importing the package loaded `HTTPClient`, which pulled in `requests` and
`tqdm`. Even printing static examples with `snaffle HELP` or reporting an
argument error paid that start-up cost.

## Decision

Defer the import of the HTTP stack until a request is made.

**`cli.main` imports `HTTPClient` after input validation.** Help and argparse
errors return first. The CLI then parses JSON and headers and checks the
timeout range before loading the client.

**`snaffle/__init__.py` resolves `HTTPClient` through a module-level
`__getattr__` (PEP 562).** `import snaffle` no longer imports `requests`;
`from snaffle import HTTPClient` still works and triggers the import on first
access. The exceptions are imported eagerly because `exceptions.py` has no
dependencies, so it is free.

**`snaffle._download` imports `tqdm` inside the function that builds the bar.**
A run without `--progress` never pays for it. (This lived on
`HTTPClient._create_progress_bar` until the progress-bar download moved into its
own module; the deferral is unchanged, only its address.)

**The same `__getattr__` resolves `__version__` from `importlib.metadata`.**
Added later, when the hand-maintained `__version__` string was replaced by a
read of the installed distribution's metadata. Deferring it keeps that read off
every `import snaffle`, where nothing needs it.

## Consequences

A module-level import anywhere on the help path can bring back the start-up
cost. The [contributor guide](../../../CONTRIBUTING.md#project-layout)
explains where to defer imports.

Static analysis sees less. `__getattr__` returns `Any`, so `HTTPClient` and
`__version__` are typed for consumers only via the `TYPE_CHECKING` block in
`__init__.py`. That block exists solely to keep the annotations visible to type
checkers. `cli.py` uses the same device to annotate `_emit_response` with
`requests.Response` without importing `requests` at run time. A
`TYPE_CHECKING` import is not a violation of this ADR, because it never
executes.

Deferred imports are harder to find. A comment at each call site explains
why the import belongs there.

### Checking lazy imports

The [1.1.0 changelog](../../../CHANGELOG.md#110---2026-07-23) records the
original start-up timings. The repository has no script to reproduce them.
Interpreter start-up and filesystem caches can also affect elapsed time.

After [setup](../../../CONTRIBUTING.md#getting-set-up), run these checks
from the repository root.

```bash
uv run --no-sync python -X dev -W error -m unittest -v \
  tests.test_init.TestPublicAPI.test_import_does_not_pull_in_requests \
  tests.test_cli.TestCLI.test_help_path_does_not_import_requests \
  tests.test_cli.TestCLI.test_invalid_input_does_not_import_the_http_stack
```

Each probe runs in a fresh Python process so imports from other tests cannot
affect the result. It checks `sys.modules` after importing `snaffle`, running
`HELP` or rejecting invalid input. Both `requests` and `tqdm` must stay unloaded.

## Alternatives considered

**Accept the start-up cost.** Defensible for a long-running program, poor for a
CLI whose most common no-op invocation is help.

**Move the examples text into a separate module with no imports.** Would have
fixed `HELP` but not `--help` or argument errors, which go through argparse in
`cli.py` and would still have pulled in the client.

**Drop `tqdm`** and hand-roll a progress bar to avoid the dependency. Not worth
it. The lazy import already removes the cost for runs that do not use it.
