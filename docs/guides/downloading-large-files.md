# Download large files

Snaffle can show a progress bar while a body downloads, and can hand you an
unread response to stream yourself.

## Show a progress bar

`--progress` is available on `GET` only:

```bash
uv run snaffle GET https://example.com/large-file.zip --progress
```

The bar appears only if the response's `Content-Length` header is at least
`HTTPClient.MIN_SIZE_FOR_PROGRESS` bytes. Smaller responses download without one. If the server sends no
`Content-Length`, the size reads as `0` and no bar is drawn. The download
still completes.

The bar is drawn by `tqdm` on stderr, so redirecting stdout leaves it visible:

```bash
uv run snaffle GET https://example.com/large-file.zip --progress > /dev/null
```

## The CLI is not a file downloader

`snaffle GET --progress` buffers the whole body in memory and prints it to
stdout in the standard three-section format. It does not write a file, and it
does not stream to stdout as bytes arrive. For binary payloads that is rarely
what you want.

To save a file, use the Python API or a purpose-built tool
(`curl -O`, `wget`).

## Stream from Python

Pass `stream=True` to read the final body in chunks. Use a context manager
for the response so an interrupted copy closes the stream.

```python
from snaffle import HTTPClient

with (
    HTTPClient() as client,
    client.get("https://example.com/large-file.zip", stream=True) as response,
    open("large-file.zip", "wb") as handle,
):
    for chunk in response.iter_content(chunk_size=HTTPClient.DOWNLOAD_CHUNK_SIZE):
        handle.write(chunk)
```

The loop writes each chunk before asking for the next. The transport and
decoder can hold more data. Choose a chunk size that suits your application.

The connection stays checked out until you read the body or close the
response. On an HTTP error, close the stream on the
[original exception](../reference/python-api.md#make_request).

## Combine your own progress bar with streaming

`show_progress` only drives the client's internal bar, which buffers. Passing
`stream=True` switches that bar off, so the two never contend for the body. To
stream *and* display progress, drive `tqdm` yourself:

```python
from snaffle import HTTPClient
from tqdm import tqdm

with HTTPClient() as client, client.get(url, stream=True) as response:
    total = int(response.headers.get("content-length", 0))

    with (
        open("large-file.zip", "wb") as handle,
        tqdm(total=total, unit="B", unit_scale=True) as bar,
    ):
        for chunk in response.iter_content(chunk_size=HTTPClient.DOWNLOAD_CHUNK_SIZE):
            handle.write(chunk)
            bar.update(response.raw.tell() - bar.n)
```

`Content-Length` counts the bytes the server sent. When the response is
compressed, `iter_content` yields more than that, so `len(chunk)` would run the
bar past 100%. `response.raw.tell()` is how many bytes have been read off the
wire, which is what the total measures.

## Limit how much you read

Snaffle does not limit the size of a response. Both reads, the plain one and the
one that feeds the progress bar, hold the whole decoded body in memory, and
`Content-Length` measures the transfer before decompression. A small compressed
response can expand to many times that size. To limit what you keep from the
final body, check each decoded chunk before adding it to the buffer.

```python
from snaffle import HTTPClient

LIMIT = 10 * 1024 * 1024

with HTTPClient() as client, client.get(url, stream=True) as response:
    body = bytearray()
    for chunk in response.iter_content(chunk_size=HTTPClient.DOWNLOAD_CHUNK_SIZE):
        if len(chunk) > LIMIT - len(body):
            raise ValueError(f"response is larger than {LIMIT} bytes")
        body += chunk
```

This limits the bytes stored in `body`. It cannot cap process memory.
[`requests` can read redirect bodies](https://requests.readthedocs.io/en/latest/_modules/requests/sessions/)
before the loop runs, even with `allow_redirects=False` when it prepares
`Response.next`. The CLI has no response size limit.

## What `show_progress=True` does

Setting `show_progress=True` on the client (or passing `--progress` on the CLI)
changes `GET` in three ways:

1. The request is sent with `stream=True`.
2. The body is drained through `iter_content` in `DOWNLOAD_CHUNK_SIZE` chunks,
   updating the bar by the bytes read off the wire, and buffered into memory.
3. The buffer is attached to the response and marked consumed, so `.text` and
   `.json()` serve it rather than re-reading a drained socket.

The result is a fully-read response, identical in behaviour to a non-streamed
one. The memory cost is the whole body.

Passing `stream=True` yourself opts out of Snaffle's drain and bar.
See [Combine your own progress bar with streaming](#combine-your-own-progress-bar-with-streaming)
to drive a bar as you read.

Without either streaming option, `requests` consumes the body and returns
the connection to the pool. See
[ADR 0001](../architecture/decisions/0001-selective-retries-and-connection-pooling.md).

## Make large text responses smaller

The optional `speedups` extra installs `brotli` and, before Python 3.14,
`backports-zstd` (Python 3.14 ships Zstandard in the standard library). urllib3
negotiates those content encodings automatically once the codecs are present,
so large text and JSON responses arrive compressed:

```bash
uv sync --extra speedups
```

This affects transfer size, not the decoded body. It does nothing for content
that is already compressed. A `.zip` or a `.jpg` gains nothing.
