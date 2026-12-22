# Security policy

## Supported versions

Only the current `main` gets security fixes. Snaffle has no tagged releases and
is not on PyPI, so updating means pulling `main` and running `uv sync --locked`
again. Earlier commits do not get backports.

The version number does not change with each fix, so it cannot show whether a
copy has one. The commit of your clone can (`git rev-parse HEAD`).

## Transport security

Run `uv sync --locked` after updating the clone. The runtime dependency
floor also applies when installing the wheel. The
[urllib3 security update](https://github.com/urllib3/urllib3/releases/tag/2.8.1)
addresses repeated gzip data and failures reading chunked responses. Use
a supported, patched Python interpreter too.

Check the environment you run Snaffle in if you use a separate installation.

```bash
uv run --no-sync python -c "import urllib3; print(urllib3.__version__)"
```

The CLI still buffers responses and follows redirects by default.
Use `--no-redirects` to stop before the next request. Read the
[security notes](docs/reference/cli.md#security-notes) before using it with
untrusted destinations.

## Reporting a vulnerability

Do not open a public issue, discussion, or pull request for a vulnerability.
Report it privately through GitHub instead:
[open a security advisory](https://github.com/maltemindedal/snaffle/security/advisories/new)
on this repository.

Include what you can of:

- The commit of your clone (`git rev-parse HEAD`), the Python version, and the
  operating system.
- The command line or a minimal script that reproduces the problem, and the
  server response it needs, if any.
- What an attacker gains: who they have to be (the server, a redirect target,
  someone on the network) and what they can read, change, or exhaust.

A confirmed vulnerability is fixed on `main`, and its `CHANGELOG.md` entry
describes it under a `Security` heading.

## Scope

Snaffle is a thin layer over `requests` and `urllib3`, and inherits some of
their defaults on purpose. The [security notes](docs/reference/cli.md#security-notes)
in the CLI reference document them: `~/.netrc` credentials replacing an
`Authorization` header, redirects followed to internal addresses, no limit on
response size on the command line, secrets visible in shell history, and what
`-v` prints. Those are known behaviour, not vulnerabilities, unless you can show
a consequence the notes do not describe.

A vulnerability in a dependency (`requests`, `urllib3`, `tqdm`, or the codecs in
the `speedups` extra) belongs to that project; report it there. Once its advisory
is public, an ordinary issue or pull request asking Snaffle to raise the version
floor is fine.
