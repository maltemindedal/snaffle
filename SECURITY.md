# Security policy

## Supported versions

Security fixes go into the latest release only; earlier versions do not get
backports. Snaffle is not on PyPI, so updating means pulling `main` and running
`uv sync` again.

| Version | Supported |
| --- | --- |
| 3.1.x | Yes |
| < 3.1 | No |

## Transport security

The [December 2026 review](docs/architecture/readiness.md) found that the
lockfile at `b505c9d` installs urllib3 2.8.0. That version is affected by
[gzip decoding](https://github.com/urllib3/urllib3/security/advisories/GHSA-8qhf-47q9-4g2j)
and [chunked response](https://github.com/urllib3/urllib3/security/advisories/GHSA-3964-798m-7ccq)
denial of service issues. A successful locked sync can still install it.

Check the environment you run Snaffle in before contacting untrusted servers.

```bash
uv run --no-sync python -c "import urllib3; print(urllib3.__version__)"
```

Use [urllib3 2.8.1 or later](https://github.com/urllib3/urllib3/releases/tag/2.8.1)
and a supported, patched Python interpreter. If the lock still selects an
affected version, run the local package in a temporary environment from the
repository root. Replace `--help` with the command you need.

```bash
uv run --no-project --with . --with 'urllib3>=2.8.1' snaffle --help
```

This resolves dependencies separately for that invocation. It leaves the
lockfile and project environment alone. A plain `uv run` still uses the
project environment. See also the
[response size and redirect risks](docs/reference/cli.md#security-notes).

## Reporting a vulnerability

Do not open a public issue, discussion, or pull request for a vulnerability.
Report it privately through GitHub instead:
[open a security advisory](https://github.com/maltemindedal/snaffle/security/advisories/new)
on this repository.

Include what you can of:

- The Snaffle version (`uv run python -c "import snaffle; print(snaffle.__version__)"`),
  the Python version, and the operating system.
- The command line or a minimal script that reproduces the problem, and the
  server response it needs, if any.
- What an attacker gains: who they have to be (the server, a redirect target,
  someone on the network) and what they can read, change, or exhaust.

A confirmed vulnerability is fixed in a new release, and its `CHANGELOG.md`
entry describes it under a `Security` heading.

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
