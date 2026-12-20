# Snaffle

A command-line HTTP client, and the Python library behind it.

> **snaffle** _(verb, informal, British)_: to take something for oneself,
> typically quickly or without permission.
>
> _"Snaffle it off the server."_

Snaffle makes one-off HTTP requests from a terminal readable: send a request,
get the status, headers, and a pretty-printed body. The same client is
importable, so a script that outgrows the command line does not have to change
tools. It supports <!-- generated: methods -->GET, POST, PUT, PATCH, DELETE, HEAD, and OPTIONS<!-- end -->, pools
connections across requests, and retries selected failures.

```bash
snaffle GET https://httpbin.org/get
```

## Quick start

Requires **Python 3.10+** and **[uv](https://docs.astral.sh/uv/)**. Snaffle is
not on PyPI; install it from a clone.

```bash
git clone https://github.com/maltemindedal/snaffle.git
cd snaffle
uv sync --group dev
uv run snaffle HELP
```

That last command checks the installation and shows worked examples. It
doesn't load the HTTP client. Check the
[transport security notice](SECURITY.md#transport-security) before sending
requests to untrusted servers.

Then make a request.

```bash
uv run snaffle GET https://httpbin.org/get
```

```
Status Code: 200

Headers:
content-type: application/json
content-length: 292

Response Body:
{
    "args": {},
    "url": "https://httpbin.org/get"
}
```

Full walkthrough: [Getting started](docs/getting-started.md).

## Usage

`-H` repeats for multiple headers. [`-d`](docs/reference/cli.md#-d---data)
sends a JSON body, including a literal `null`.
Use a dummy token with an echo service. Read the
[security notes](docs/reference/cli.md#security-notes) before using credentials.

```bash
snaffle POST https://httpbin.org/post \
  -d '{"key": "value"}' \
  -H "Authorization: Bearer token123" \
  -v
```

The same request from Python:

```python
from snaffle import HTTPClient

with HTTPClient(timeout=10) as client:
    response = client.post(
        "https://httpbin.org/post",
        json={"key": "value"},
        headers={"Authorization": "Bearer token123"},
    )
    print(response.json())
```

`response` is a `requests.Response`. Use the client as a context manager because
it owns a connection pool. Later requests can reuse an open connection.
Before sending an upload, read about
[retries and redirects](docs/guides/using-as-a-library.md#one-shot-uploads).

## Documentation

| | |
| --- | --- |
| [Getting started](docs/getting-started.md) | Clone to first request, in about ten minutes. |
| [Use as a library](docs/guides/using-as-a-library.md) | Batching, error handling, custom bodies, tuning. |
| [Download large files](docs/guides/downloading-large-files.md) | Progress bars and streaming. |
| [Troubleshooting](docs/guides/troubleshooting.md) | Symptom-first fixes. |
| [CLI reference](docs/reference/cli.md) | Every command and flag, exit codes, security notes. |
| [Python API reference](docs/reference/python-api.md) | `HTTPClient`, constants, exceptions. |
| [Architecture](docs/architecture/overview.md) | How it fits together, and why. |

The full index is [docs/README.md](docs/README.md).

## Project structure

```
src/snaffle/   The package (import name: snaffle). src-layout, so tests
               exercise the installed distribution.
tests/         One unittest module per source module.
docs/          All documentation. Start at docs/README.md.
.github/       CI runs the gate and checks the installed wheel on each tested Python.
.agents/       Project skills for coding agents (verify-snaffle).
.claude/       A symlink per skill in .agents/, for Claude Code.
```

The package is fully typed and ships a PEP 561 `py.typed` marker, so downstream
type checkers use its annotations without extra configuration.

## Contributing

Setup, conventions, and the checks CI runs are in
[CONTRIBUTING.md](CONTRIBUTING.md). Changes are recorded in
[CHANGELOG.md](CHANGELOG.md).

## License

Snaffle's code and documentation use the [MIT License](LICENSE). Keep the
copyright and permission notices with copies or substantial portions.

The [code of conduct](CODE_OF_CONDUCT.md#attribution) uses CC BY-SA 4.0.
See [third-party notices](THIRD_PARTY_NOTICES.md) for material in older
checkouts.
