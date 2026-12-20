# Snaffle documentation

Everything written about Snaffle, grouped by what you are trying to do. If you
are not sure where to start, start with [Getting started](getting-started.md).

The documentation follows the [Diátaxis](https://diataxis.fr/) split: learning,
tasks, lookup, understanding.

## Tutorial

For a first pass. Read top to bottom, at a keyboard.

| Document | What it covers | Who it is for |
| --- | --- | --- |
| [Getting started](getting-started.md) | Clone to first request, step by step: install with uv, make CLI requests, send a JSON body, add headers, read an error, then do the same from Python. | Anyone using Snaffle for the first time. |

## How-to guides

For a specific goal, when you already know your way around.

| Document | What it covers | Who it is for |
| --- | --- | --- |
| [Use Snaffle as a library](guides/using-as-a-library.md) | Client lifetime, batching requests over one connection, error handling, non-JSON bodies, tuning timeouts and retries, overriding defaults by subclassing. | Developers calling `HTTPClient` from Python. |
| [Download large files](guides/downloading-large-files.md) | Progress bars, `--progress` behaviour, streaming to disk from Python, and the `speedups` extra. | Anyone moving payloads big enough to care. |
| [Troubleshooting](guides/troubleshooting.md) | Symptom-first fixes: `command not found`, import errors, JSON and header parse failures, hangs, missing progress bars, retries that will not reproduce in tests. | Anyone with something not working. |

## Reference

Factual. The tables that list what the code holds are generated from it. Not
meant to be read end to end.

| Document | What it covers | Who it is for |
| --- | --- | --- |
| [CLI reference](reference/cli.md) | Every command, alias and flag (generated from the parser), behaviour `--help` does not cover, output format, exit codes, security notes, options unavailable through the CLI. | Anyone writing a command line or a script. |
| [Python API reference](reference/python-api.md) | `HTTPClient` constructor arguments, attributes, class constants, and methods; the exception hierarchy, with run examples of how timeouts map; the generated retry table. | Developers integrating the library. |

There is no configuration reference: Snaffle itself reads no environment
variables and no configuration files. Configure it with CLI flags, constructor
arguments, and the class constants documented above. The `requests` library
underneath does read the environment (proxies, CA bundles) and `~/.netrc`; the
[security notes](reference/cli.md#security-notes) list what that means in
practice.

## Explanation

The why. Read when you want to know how the pieces fit or why something is the
way it is.

| Document | What it covers | Who it is for |
| --- | --- | --- |
| [Architecture overview](architecture/overview.md) | System context and request-flow diagrams, module responsibilities, the design commitments, testing strategy, and explicit non-goals. | Contributors, and anyone deciding whether Snaffle fits. |
| [Engineering readiness review](architecture/readiness.md) | Release risks, evidence and proposed acceptance checks from December 2026. | Maintainers and contributors planning changes. |

### Decision records

| ADR | Decision |
| --- | --- |
| [0001. Selective retries and a pooled session](architecture/decisions/0001-selective-retries-and-connection-pooling.md) | Why the adapter retries some failures, where its method filter applies and why a client needs closing. |
| [0002. Lazy imports on the CLI help path](architecture/decisions/0002-lazy-imports-on-the-cli-help-path.md) | Why `requests` is imported in three unusual places, and what guards the saving. |
| [0003. src-layout and a lowercase package name](architecture/decisions/0003-src-layout-and-a-lowercase-package-name.md) | Why the package moved under `src/`, why it was renamed twice, and why both renames were major versions. |
| [0004. Inject the session](architecture/decisions/0004-inject-the-session.md) | Why the constructor accepts a session, why the client closes only the one it built, why `retries` does not reach an injected one, and what that costs the public interface. |
| [0005. Redirect credentials](architecture/decisions/0005-redirect-credentials.md) | How the default session handles API keys and how to stop before a redirect. |

## Project documents

Outside `docs/`, at the repository root.

| Document | What it covers |
| --- | --- |
| [README](../README.md) | Overview, quick start, and links to the rest of the documentation. |
| [CONTRIBUTING](../CONTRIBUTING.md) | Development setup, conventions, the checks CI runs, and the retry-testing trap. |
| [CODE_OF_CONDUCT](../CODE_OF_CONDUCT.md) | Contributor Covenant 3.0, and how to report a violation. |
| [SECURITY](../SECURITY.md) | Supported versions, how to report a vulnerability privately, and what is out of scope. |
| [CHANGELOG](../CHANGELOG.md) | Every user-visible change, [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format, semantic versioning. |
| [LICENSE](../LICENSE) | MIT License. |

`AGENTS.md` is not project documentation. It holds the commands, conventions
and gotchas that coding agents need in this repository.

## Keeping this index accurate

Every file under `docs/` appears in a table above. Add a row whenever you add a
document.
