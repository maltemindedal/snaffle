"""Test cases for the progress-bar download buffering."""

from __future__ import annotations

import io
import unittest
from typing import Any, cast
from unittest.mock import MagicMock, call, patch

import requests
from tests._isolation import setUpModule  # noqa: F401
from typing_extensions import override

from snaffle._download import buffer_into, release, should_buffer

MIB = 1024 * 1024


def _unread_response(content_length: str | None, chunks: list[bytes]) -> Any:
    """Builds a stand-in for an unread response that yields `chunks`."""
    response = MagicMock()
    response.headers = (
        {} if content_length is None else {"content-length": content_length}
    )
    response.iter_content.return_value = chunks
    return response


def _wire_response(
    steps: list[tuple[bytes, int]], length: int, wire_after_body: int | None = None
) -> Any:
    """Builds an unread response whose `raw.tell()` follows the wire, not the chunks.

    Each step is a decoded chunk and the position on the wire once it was read, so
    a compressed body is short on the wire and long once decoded.
    `wire_after_body` moves the position again after the last chunk, the way a
    trailer read at the end of the stream does.
    """
    position = 0

    def body() -> Any:
        nonlocal position
        for chunk, wire in steps:
            position = wire
            yield chunk
        if wire_after_body is not None:
            position = wire_after_body

    response = MagicMock()
    response.headers = {"content-length": str(length)}
    response.iter_content.return_value = body()
    response.raw.tell.side_effect = lambda: position
    return response


class TestShouldBuffer(unittest.TestCase):
    """Test cases for deciding whether the client drains a body itself."""

    def test_get_with_progress_buffers(self) -> None:
        """Test the one case worth streaming for: a GET that can draw a bar."""
        self.assertTrue(should_buffer("GET", True, {}))

    def test_get_without_progress_does_not_buffer(self) -> None:
        """Test nothing is streamed when there is no bar to feed."""
        self.assertFalse(should_buffer("GET", False, {}))

    def test_other_methods_do_not_buffer(self) -> None:
        """Test the progress bar is a GET feature only."""
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
            with self.subTest(method=method):
                self.assertFalse(should_buffer(method, True, {}))

    def test_explicit_stream_opts_out(self) -> None:
        """Test a caller who asked to stream keeps the body: no drain, no bar."""
        self.assertFalse(should_buffer("GET", True, {"stream": True}))

    def test_explicit_stream_false_still_buffers(self) -> None:
        """Test `stream=False` is not an opt-out: it asks for a read response."""
        self.assertTrue(should_buffer("GET", True, {"stream": False}))


class TestBufferInto(unittest.TestCase):
    """Test cases for draining a body through a progress bar."""

    def test_body_is_attached_to_the_response_and_marked_consumed(self) -> None:
        """Test `.text` serves the buffer rather than re-reading a drained socket."""
        response = requests.Response()
        response.status_code = 200
        response.headers["content-length"] = "8"
        cast(Any, response).raw = io.BytesIO(b"payload!")

        buffer_into(response, chunk_size=4, min_size=MIB, desc="Downloading")

        self.assertEqual(response._content, b"payload!")
        self.assertTrue(cast(Any, response)._content_consumed)
        self.assertEqual(response.text, "payload!")

    def test_chunks_are_read_at_the_requested_size(self) -> None:
        """Test the client's chunk size reaches `iter_content` unchanged."""
        response = _unread_response("4", [b"data"])

        buffer_into(response, chunk_size=1234, min_size=MIB, desc="Downloading")

        response.iter_content.assert_called_once_with(chunk_size=1234)

    def test_empty_chunks_are_skipped(self) -> None:
        """Test keep-alive chunks neither reach the buffer nor advance the bar."""
        response = _unread_response(str(6 * MIB), [b"ab", b"", b"cd"])

        with patch("tqdm.tqdm") as mock_tqdm:
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Downloading")

        self.assertEqual(response._content, b"abcd")
        self.assertEqual(
            mock_tqdm.return_value.update.call_args_list, [call(2), call(2)]
        )

    def test_bar_is_drawn_at_the_threshold(self) -> None:
        """Test the size comparison is inclusive: exactly the minimum draws a bar."""
        response = _unread_response(str(5 * MIB), [b"data"])

        with patch("tqdm.tqdm") as mock_tqdm:
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Downloading x")

        mock_tqdm.assert_called_once_with(
            total=5 * MIB, unit="B", unit_scale=True, desc="Downloading x"
        )
        mock_tqdm.return_value.close.assert_called_once()

    def test_body_below_the_threshold_is_buffered_without_a_bar(self) -> None:
        """Test a small download is drained silently."""
        response = _unread_response(str(4 * MIB), [b"data"])

        with patch("tqdm.tqdm") as mock_tqdm:
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Downloading")

        mock_tqdm.assert_not_called()
        self.assertEqual(response._content, b"data")

    def test_missing_content_length_draws_no_bar(self) -> None:
        """Test a server that sends no length reads as 0, and the body still lands."""
        response = _unread_response(None, [b"data"])

        with patch("tqdm.tqdm") as mock_tqdm:
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Downloading")

        mock_tqdm.assert_not_called()
        self.assertEqual(response._content, b"data")

    def test_an_unparsable_content_length_reads_as_zero(self) -> None:
        """Test a garbled length is treated like a missing one, not a crash.

        Regression: `int()` raised a bare `ValueError` before the body was read,
        so a response that `requests` handles fine without a progress bar failed
        with one. `5, 5` is what urllib3 reports for a duplicated header.
        """
        for length in ("abc", "5, 5", "5.5", ""):
            with self.subTest(length=length):
                response = _unread_response(length, [b"data"])

                with patch("tqdm.tqdm") as mock_tqdm:
                    buffer_into(
                        response, chunk_size=8, min_size=5 * MIB, desc="Downloading"
                    )

                mock_tqdm.assert_not_called()
                self.assertEqual(response._content, b"data")

    def test_the_bar_advances_by_bytes_read_off_the_wire(self) -> None:
        """Test a compressed body moves the bar by what was sent, not what it decodes to.

        Regression: the total is the `Content-Length`, which counts compressed
        bytes, but the bar was advanced by decoded chunks, so it ran past 100%.
        """
        response = _wire_response(
            [(b"x" * 1000, 10), (b"y" * 1000, 20)], length=6 * MIB
        )

        with patch("tqdm.tqdm") as mock_tqdm:
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Downloading")

        self.assertEqual(
            mock_tqdm.return_value.update.call_args_list, [call(10), call(10)]
        )
        self.assertEqual(len(response._content), 2000, "the buffer is still decoded")

    def test_bytes_read_after_the_last_chunk_still_reach_the_bar(self) -> None:
        """Test the bar is completed by bytes read once the stream has ended."""
        response = _wire_response(
            [(b"x" * 1000, 8)], length=6 * MIB, wire_after_body=10
        )

        with patch("tqdm.tqdm") as mock_tqdm:
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Downloading")

        self.assertEqual(
            mock_tqdm.return_value.update.call_args_list, [call(8), call(2)]
        )

    def test_a_position_that_cannot_be_trusted_is_counted_decoded(self) -> None:
        """Test the bar falls back to decoded bytes whenever `raw.tell()` misleads.

        Regression: `tell()` stays at zero for a chunked body and for a response
        served by a caching session, which froze the bar at 0%. A stand-in
        transport may also return something that is not a count, run backwards,
        or fail part-way through.
        """

        def raising_after(calls: int) -> Any:
            seen = 0

            def tell() -> int:
                nonlocal seen
                seen += 1
                if seen > calls:
                    raise OSError("not seekable")
                return seen

            return tell

        # Each case: the `tell` behaviour, and the steps the bar is advanced by.
        cases: dict[str, tuple[Any, list[int]]] = {
            "never moves": (lambda: 0, [2, 2]),
            "not a number": (lambda: None, [2, 2]),
            "not an integer": (lambda: 1.5, [2, 2]),
            "raises": (raising_after(0), [2, 2]),
            # The first chunk is counted by its wire position, then decoded bytes.
            "raises mid-body": (raising_after(1), [1, 2]),
        }
        for name, (tell, expected) in cases.items():
            with self.subTest(tell=name):
                response = _unread_response(str(6 * MIB), [b"ab", b"cd"])
                response.raw.tell.side_effect = tell

                with patch("tqdm.tqdm") as mock_tqdm:
                    buffer_into(
                        response, chunk_size=8, min_size=5 * MIB, desc="Downloading"
                    )

                steps = [
                    c.args[0] for c in mock_tqdm.return_value.update.call_args_list
                ]
                self.assertEqual(steps, expected)
                self.assertEqual(response._content, b"abcd")

    def test_a_position_that_runs_backwards_is_no_longer_trusted(self) -> None:
        """Test a position that goes down stops being used, rather than feeding tqdm."""
        positions = iter([5, 3, 9, 9])
        response = _unread_response(str(6 * MIB), [b"ab", b"cd", b"ef"])
        response.raw.tell.side_effect = lambda: next(positions)

        with patch("tqdm.tqdm") as mock_tqdm:
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Downloading")

        steps = [c.args[0] for c in mock_tqdm.return_value.update.call_args_list]
        self.assertEqual(steps, [5, 2, 2], "then counted decoded, never negative")

    def test_a_response_without_a_raw_stream_still_downloads(self) -> None:
        """Test a duck-typed response, such as an autospecced mock, has no `raw`.

        A test double built with `MagicMock(spec=requests.Response)` has no
        instance attributes such as `raw`. It must not fail, with a bar or without.
        """
        for length in ("4", str(6 * MIB)):
            with self.subTest(content_length=length):
                response = MagicMock(spec=requests.Response)
                response.headers = {"content-length": length}
                response.iter_content.return_value = [b"ab", b"cd"]

                with patch("tqdm.tqdm"):
                    buffer_into(
                        response, chunk_size=8, min_size=5 * MIB, desc="Downloading"
                    )

                self.assertEqual(response._content, b"abcd")

    def test_bar_is_closed_when_the_body_fails_midway(self) -> None:
        """Test a broken download does not leave the terminal owned by tqdm."""
        response = _unread_response(str(6 * MIB), [])
        response.iter_content.side_effect = requests.exceptions.ChunkedEncodingError(
            "boom"
        )

        with (
            patch("tqdm.tqdm") as mock_tqdm,
            self.assertRaises(requests.exceptions.ChunkedEncodingError),
        ):
            buffer_into(response, chunk_size=8, min_size=5 * MIB, desc="Download")

        mock_tqdm.return_value.close.assert_called_once()

    def test_a_failing_bar_close_keeps_the_read_error(self) -> None:
        """An error on stderr must not replace the cause of the failed download."""
        response = _unread_response(str(6 * MIB), [])
        failure = requests.exceptions.ChunkedEncodingError("truncated")
        response.iter_content.side_effect = failure
        with patch("tqdm.tqdm") as bar:
            bar.return_value.close.side_effect = OSError("stderr closed")
            with self.assertRaises(requests.exceptions.ChunkedEncodingError) as caught:
                buffer_into(response, chunk_size=8, min_size=1, desc="Download")
        self.assertIs(caught.exception, failure)
        bar.return_value.close.assert_called_once()

    def test_a_partial_buffer_is_freed_on_failure(self) -> None:
        """An exception traceback can keep the download frame alive."""
        response = _unread_response(None, [b"partial"])
        response._content = response._content_consumed = False
        buffer = io.BytesIO()
        with patch("snaffle._download.io") as download_io, patch("tqdm.tqdm") as bar:
            download_io.BytesIO.return_value = buffer
            bar.return_value.update.side_effect = OSError("stderr closed")
            with self.assertRaisesRegex(OSError, "stderr closed"):
                buffer_into(response, chunk_size=8, min_size=0, desc="Download")
        self.assertTrue(buffer.closed)
        self.assertIs(response._content, False)
        self.assertIs(response._content_consumed, False)


class _BrokenBody(io.BytesIO):
    """A raw stream that fails on the first read, as a truncated body does."""

    @override
    def read(self, _size: int | None = -1, /) -> bytes:
        """Raises the error `requests` reports for a body cut off mid-way."""
        raise requests.exceptions.ChunkedEncodingError("boom")


def _error_response(raw: io.BytesIO) -> requests.Response:
    """Builds an unread 500 response whose body is still on `raw`."""
    response = requests.Response()
    response.status_code = 500
    response.raw = raw
    return response


class TestRelease(unittest.TestCase):
    """Test cases for reading the error body of a stream the client asked for.

    `TestErrorBodyDrain` and `TestRetryAgainstRealServer` in
    `tests/test_http_client.py` check the same behaviour against a socket.
    """

    def test_the_error_body_is_read_and_stays_readable(self) -> None:
        """Test the body is consumed, so the connection can go back to the pool."""
        response = _error_response(io.BytesIO(b'{"error": "missing"}'))

        release(response)

        self.assertTrue(cast(Any, response)._content_consumed)
        self.assertEqual(response.text, '{"error": "missing"}')

    def test_a_body_that_cannot_be_read_closes_the_response(self) -> None:
        """Test a failed read is not raised, and still frees the connection."""
        raw = _BrokenBody()
        response = _error_response(raw)

        release(response)

        self.assertTrue(raw.closed)

    def test_a_failed_close_does_not_replace_the_http_status(self) -> None:
        """The status is still available when the read and cleanup both fail."""
        with _BrokenBody() as raw:
            response = _error_response(raw)
            with patch.object(
                response, "close", side_effect=OSError("close failed")
            ) as close:
                release(response)
            close.assert_called_once()
            self.assertEqual(response.status_code, 500)

    def test_interrupted_error_read_closes_and_propagates_the_interrupt(self) -> None:
        """Ctrl+C during a status error drain still releases the unread body."""
        raw = io.BytesIO(b"error")
        self.addCleanup(raw.close)
        with (
            patch.object(raw, "read", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            release(_error_response(raw))
        self.assertTrue(raw.closed)


if __name__ == "__main__":
    unittest.main()
