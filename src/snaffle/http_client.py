"""HTTP client with configurable timeouts, retries, and download progress.

The client keeps a pooled :class:`requests.Session` alive for its lifetime, so
repeated calls to the same host reuse an established TCP/TLS connection instead
of paying for a fresh handshake each time.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Iterator, Mapping
from io import DEFAULT_BUFFER_SIZE
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, runtime_checkable

import requests
from requests.adapters import HTTPAdapter
from requests.auth import HTTPBasicAuth
from requests.sessions import merge_setting
from requests.structures import CaseInsensitiveDict
from requests.utils import get_auth_from_url
from urllib3.exceptions import HTTPError
from urllib3.response import BaseHTTPResponse
from urllib3.util import parse_url
from urllib3.util.retry import Retry

from snaffle._download import buffer_into, close_on_failure, release, should_buffer
from snaffle._terminal import for_stdout
from snaffle.exceptions import HTTPClientError, HTTPConnectionError, ResponseError

__all__ = ["HTTPClient", "ProgressBar"]

if TYPE_CHECKING:
    from typing_extensions import override as _override
else:
    # typing.override requires Python 3.12. Keep typing_extensions dev-only.
    def _override(method: Any) -> Any:
        return method


#: Lets `__enter__` return the type of a subclass.
_ClientT = TypeVar("_ClientT", bound="HTTPClient")


#: Request headers whose values `verbose` never prints.
_SECRET_HEADERS = frozenset(
    {"authorization", "proxy-authorization", "cookie", "x-api-key"}
)
#: Keyword arguments whose values are credentials or carry them, such as the
#: password in the URL of an authenticating proxy, and are never printed.
_SECRET_KWARGS = ("auth", "cookies", "proxies")

#: What a codec raises on a corrupt body. Brotli and zstd errors have no base
#: class but `Exception`. `OSError` is left out, because a caller's file can
#: raise it.
_DECODER_ERRORS = tuple(
    error for error in BaseHTTPResponse.DECODER_ERROR_CLASSES if error is not OSError
)

#: Splits a URL into what precedes the host part, the host part with any user
#: information, and the rest. A scheme needs a slash after it, because in
#: `user:password@host` the user name looks like one.
_URL_PARTS = re.compile(
    r"""\A(\s*['"]?(?:(?:https?:|[a-z][a-z0-9+.-]*:(?=[/\\]))?[/\\]*))"""
    r"([^/?#\\]*)(.*)\Z",
    re.IGNORECASE | re.DOTALL,
)
#: An absolute URL that starts a word, split after the scheme.
_URL_IN_TEXT = re.compile(r"(?<!\S)([^\s/?#]*:)(//\S*)")
#: Messages that end with a URL as it was given, spaces included.
_URL_AT_END = re.compile(
    r"\A(Failed to parse: |No connection adapters were found for )(.*)\Z", re.DOTALL
)
#: Messages in which urllib3 or urllib.parse quotes the part of a URL it rejects.
_QUOTED_PART = re.compile(
    r"""\A(Failed\ to\ parse:\ (?:Host\ |Name\ )?|netloc\ |)
    ((['"]).*\3)
    (\ (?:is\ not\ a\ valid|contains\ invalid|does\ not\ appear\ to\ be)\ .*)\Z""",
    re.DOTALL | re.VERBOSE,
)
#: The message with which `http.client` quotes a header, such as a cookie.
_QUOTED_HEADER = "Invalid header value "
_QUOTED_PORT = re.compile(
    r"\A(Port could not be cast to integer value as )(.*)\Z", re.DOTALL
)


def _header_name(name: object) -> str:
    """Returns a header name as lower-case text.

    `requests` accepts a header name as `bytes`, which `str()` would turn into
    `"b'authorization'"`, so it is decoded first.
    """
    text = name.decode("latin-1") if isinstance(name, bytes) else str(name)
    return text.lower()


def _is_secret_header(name: object) -> bool:
    """Reports whether a request header called `name` carries a credential."""
    return _header_name(name) in _SECRET_HEADERS


def _redacted(kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Returns a copy of `kwargs` that is safe to print, for `verbose` output.

    The values of the credential headers and of the `auth`, `cookies` and
    `proxies` arguments are replaced by `<redacted>`. Nothing else changes: the
    JSON body, `data`, `params` and the other headers are shown as given, and
    the request that is sent still carries the real values.
    """
    shown = dict(kwargs)
    for name in _SECRET_KWARGS:
        if name in shown:
            shown[name] = "<redacted>"
    headers = shown.get("headers")
    if isinstance(headers, Mapping):
        shown["headers"] = {
            key: "<redacted>" if _is_secret_header(key) else value
            for key, value in headers.items()
        }
    return shown


def _is_host(authority: str) -> bool:
    """Reports whether `authority` is a host with an optional port."""
    try:
        return parse_url(f"http://{authority}").host is not None
    except HTTPError:
        return False


def _without_userinfo(url: str) -> str:
    """Returns `url` without the user name and password before its host.

    An `@` in a path or query is not user information, so it stays. The
    exception is a URL whose host part cannot be parsed. A raw `/`, `?` or `#`
    in a password causes that, so everything up to the last `@` is replaced by
    `<redacted>`. Without that mark, a mistyped URL could name another host.
    """
    if "@" not in url:
        return url
    [(prefix, authority, rest)] = _URL_PARTS.findall(url)
    user, _, host = authority.rpartition("@")
    if user == "<redacted>":
        # Already cleaned. An error message can pass through here twice.
        return url
    if "@" in rest and not _is_host(host):
        return f"{prefix}<redacted>@{rest.rpartition('@')[2]}"
    return f"{prefix}{host}{rest}"


def _shown_url(url: str | bytes) -> str:
    """Returns the caller's `url` as text that is safe to show.

    `requests` accepts `bytes`, which print as `b'...'`.
    """
    if isinstance(url, bytes):
        # Latin-1 maps every byte to one character and back.
        return str(_without_userinfo(url.decode("latin-1")).encode("latin-1"))
    return _without_userinfo(str(url))


def _host_parts(url: str) -> set[str]:
    """Returns the pieces of the host part of `url` that a parser may quote."""
    [(_, authority, _)] = _URL_PARTS.findall(url)
    authority = authority.rpartition("@")[2]
    return {authority, authority.rpartition(":")[0], *re.split("[.:]", authority)}


def _shown_error(error: Exception, url: str | bytes) -> str:
    """Returns the text of `error` without the credentials of any URL in it.

    The text comes from `requests`, urllib3 or the standard library. The URL in
    it can be the caller's, a normalized copy, a redirect target or a proxy, and
    a parser can quote only the part it rejects. That part is replaced by
    `<redacted>` unless it belongs to the visible host of a known URL. `error`
    keeps its own text.

    Args:
        error (Exception): The exception to describe.
        url (str | bytes): The URL the caller asked for.

    Returns:
        str: The text to print or to put in a new exception.
    """
    # The original names a character or byte, which can be part of a password.
    if isinstance(error, UnicodeEncodeError):
        return f"{error.encoding!r} codec can't encode a character: {error.reason}"
    if isinstance(error, UnicodeDecodeError):
        return f"{error.encoding!r} codec can't decode a byte: {error.reason}"

    text = str(error)
    if text.startswith(_QUOTED_HEADER):
        return f"{_QUOTED_HEADER}<redacted>"
    given = url.decode("utf-8", "replace") if isinstance(url, bytes) else str(url)
    known = [
        # requests drops leading whitespace.
        given.lstrip(),
        # The redirect target, if that is what failed.
        getattr(getattr(error, "request", None), "url", None),
    ]
    visible: set[str] = set()
    for address in known:
        if not isinstance(address, str):
            continue
        shown = _without_userinfo(address)
        visible |= _host_parts(shown)
        if shown != address:
            text = text.replace(address, shown)
            text = text.replace(repr(address), repr(shown))

    if part := _QUOTED_PART.match(text) or _QUOTED_PORT.match(text):
        if part[2] in map(repr, visible):
            return text
        return text[: part.start(2)] + "'<redacted>'" + text[part.end(2) :]
    if part := _URL_AT_END.match(text):
        return f"{part[1]}{_without_userinfo(part[2])}"
    return _URL_IN_TEXT.sub(lambda m: m[1] + _without_userinfo(m[2]), text)


def _origin(url: str) -> tuple[str | None, str | None, int | None]:
    """Return the scheme, normalized host and effective port for a request."""
    parsed = parse_url(url)
    port = parsed.port
    if port is None and parsed.scheme is not None:
        port = requests.utils.DEFAULT_PORTS.get(parsed.scheme)
    return parsed.scheme, parsed.host, port


def _auth_from_url(request: requests.PreparedRequest) -> requests.PreparedRequest:
    """Applies the user name and password in the URL, if it has any.

    `requests` does this when it finds no other credentials. Passed as `auth`,
    it stops `requests` from looking in `~/.netrc` and changes nothing else.
    """
    credentials = get_auth_from_url(request.url or "")
    return HTTPBasicAuth(*credentials)(request) if any(credentials) else request


class _DefaultSession(requests.Session):
    """Send the caller's credentials as given, and only where they belong."""

    @_override
    def prepare_request(self, request: requests.Request) -> requests.PreparedRequest:
        """Keep an explicit `Authorization` header instead of a netrc entry."""
        if self.trust_env and not request.auth and not self.auth:
            headers = merge_setting(
                request.headers, self.headers, dict_class=CaseInsensitiveDict
            )
            if any(_header_name(name) == "authorization" for name in headers or ()):
                # The caller can use the original again.
                request = copy.copy(request)
                request.auth = _auth_from_url
        return super().prepare_request(request)

    @_override
    def rebuild_auth(
        self, prepared_request: requests.PreparedRequest, response: requests.Response
    ) -> None:
        """Keep credentials where they were sent and drop them elsewhere.

        A redirect to another origin loses the copied API key. `requests` decides
        whether `Authorization` can stay. If it can, a netrc entry does not
        replace it.
        """
        source = response.request.url
        target = prepared_request.url
        sent = prepared_request.headers.get("Authorization")
        super().rebuild_auth(prepared_request, response)
        if source is None or target is None:
            prepared_request.headers.pop("X-Api-Key", None)
            return
        if sent is not None and not self.should_strip_auth(source, target):
            prepared_request.headers["Authorization"] = sent
        if "X-Api-Key" in prepared_request.headers and _origin(source) != _origin(
            target
        ):
            del prepared_request.headers["X-Api-Key"]


@runtime_checkable
class _Reader(Protocol):
    """File-like uploads can supply read() without supporting iteration."""

    def read(self, size: int, /) -> bytes | str: ...


class _OneShotBody:
    """Let urllib3 retry a connection only until it starts reading the upload."""

    def __init__(self, body: _Reader | Iterable[bytes | str]) -> None:
        self._body = body
        self._started = False

    def tell(self) -> int:
        """Give urllib3 a starting position so it calls seek before retrying."""
        return 0

    def seek(self, offset: int) -> None:
        """Refuse a rewind once any part of the stream might have been sent."""
        if self._started or offset != 0:
            raise OSError("Cannot rewind a one-shot upload")

    def __iter__(self) -> Iterator[bytes | str]:
        """Stream a reader or iterable without retaining a copy."""
        self._started = True
        if isinstance(self._body, _Reader):
            while chunk := self._body.read(DEFAULT_BUFFER_SIZE):
                yield chunk
        else:
            yield from self._body


def _is_buffer(body: Any) -> bool:
    """Match urllib3, which reads files first and sends buffers in one piece."""
    if hasattr(body, "read"):
        return False
    try:
        with memoryview(body):
            return True
    except TypeError:
        return False


class _UploadAdapter(HTTPAdapter):
    """Protect uploads at the boundary shared by retries and redirects."""

    @_override
    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        """Keep prepared bytes and rewindable files on the normal retry path."""
        body = request.body
        # Requests copies the prepared request on a 307 or 308, sharing its body.
        if isinstance(body, _OneShotBody):
            raise requests.exceptions.UnrewindableBodyError(
                "Cannot resend a one-shot upload", request=request
            )
        # Requests records the initial file position during preparation. Without
        # it, even a reader with seek() can reach a redirect at end of file.
        if (
            body is not None
            and not isinstance(body, (str, bytes))
            and not _is_buffer(body)
            and not (
                isinstance(getattr(request, "_body_position", None), int)
                and callable(getattr(body, "seek", None))
            )
        ):
            request.body = _OneShotBody(body)
        return super().send(request, *args, **kwargs)


class ProgressBar(Protocol):
    """Protocol for the subset of progress-bar methods used by the client.

    Defined here because it is part of this module's documented API.
    `_download` builds the bars and refers to this protocol under
    `TYPE_CHECKING` only, so the dependency between the two modules still runs
    one way at run time.
    """

    def update(self, n: float | None = 1) -> bool | None:
        """Advance the progress display by the provided number of bytes."""

    def close(self) -> None:
        """Close the progress display and release any related resources."""


class HTTPClient:
    """Send HTTP requests through a pooled session.

    The client accepts the methods in :attr:`ALLOWED_METHODS`. Its settings
    control timeouts, retries, verbose logging, and download progress.

    Connections are pooled across requests, so a client owns an operating-system
    resource. Use it as a context manager, or call :meth:`close`, to release the
    pool when you are done with it::

        with HTTPClient() as client:
            client.get("https://example.com")

    The session is built by :meth:`_build_session` unless one is passed to the
    constructor. A client closes only a session it built. A session passed by
    the caller may be shared, so the caller remains responsible for closing it.

    Pass a session to substitute the transport without patching
    `requests.Session.request`. A mock there sits above the adapter and cannot
    observe a retry. An injected session supplies its own adapters, retry policy,
    and connection pool. `retries` only configures the default session.

    Retries use exponential backoff and are applied to:

    * connection failures, for every method, because a request that never reached
      the server cannot have been acted on twice;
    * read failures before the response body and eligible statuses, for
      idempotent methods only.

    Redirects are separate. A redirect can repeat a write. The default
    session removes ``X-Api-Key`` on a change of origin. Its adapter refuses
    to resend a one-shot upload once reading starts.

    The backoff means a request that is going to fail takes longer to say so, in
    exchange for not hammering a server that is already struggling.

    Attributes:
        timeout (int): The request timeout in seconds.
        retries (int): Attempt budget per call to the default adapter.
        verbose (bool): Whether to log requests and responses.
        show_progress (bool): Whether to show progress for large downloads.
        allowed_methods (frozenset): The methods this instance accepts, read by
            every request. Initialised from :attr:`ALLOWED_METHODS`.
        MIN_SIZE_FOR_PROGRESS (int): The minimum file size in bytes to trigger the progress bar.
    """

    ALLOWED_METHODS = frozenset(
        {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
    )
    #: Raised from 8 KiB: larger reads mean fewer syscalls and fewer progress-bar
    #: refreshes per megabyte.
    DOWNLOAD_CHUNK_SIZE = 65536
    MIN_SIZE_FOR_PROGRESS = 5 * 1024 * 1024  # 5MB
    #: Status codes worth retrying. Retrying anything else (a 404, a 401) only
    #: multiplies the latency of a request that was never going to succeed.
    RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
    POOL_SIZE = 16

    def __init__(
        self,
        timeout: int = 30,
        retries: int = 3,
        verbose: bool = False,
        show_progress: bool = False,
        session: requests.Session | None = None,
    ) -> None:
        """Initializes the HTTPClient with configuration options.

        Args:
            timeout (int, optional): The timeout for HTTP requests in seconds. Defaults to 30.
            retries (int, optional): Attempt budget per call to the default
                adapter, including the first attempt. Defaults to 3.
            verbose (bool, optional): Whether to log requests and responses. Defaults to False.
            show_progress (bool, optional): Whether to show progress for large downloads. Defaults to False.
            session (requests.Session, optional): A session to send through. Defaults
                to one built by :meth:`_build_session`. A session passed here is
                used as supplied. `retries` only configures the default session;
                an injected session gets its retry policy and connection pool from
                its mounted adapters. The client does not close an injected
                session. See :meth:`close`.
        """
        if timeout <= 0:
            raise ValueError("timeout must be greater than 0")
        if retries <= 0:
            raise ValueError("retries must be greater than 0")

        self.timeout = timeout
        self.retries = retries
        self.verbose = verbose
        self.show_progress = show_progress
        self.allowed_methods = self.ALLOWED_METHODS
        self._owns_session = session is None
        self.session = self._build_session(retries) if session is None else session

    @classmethod
    def _build_session(cls, retries: int) -> requests.Session:
        """Builds a session whose adapters pool connections and retry with backoff.

        urllib3 applies its idempotent-method filter to read errors and to
        retryable statuses, but not to connection errors. A request that never
        left the machine cannot have been processed twice, so retrying it is safe
        for every method. That asymmetry is deliberate; see the class docstring.
        """
        # `retries` counts total attempts; urllib3 counts retries after the first.
        retry = Retry(
            total=retries - 1,
            # Unclassified errors can follow delivery and bypass the method filter.
            other=0,
            status_forcelist=sorted(cls.RETRY_STATUSES),
            backoff_factor=0.3,
            respect_retry_after_header=True,
            # urllib3 allows a server to ask for up to six hours per retry. Two
            # minutes is its own ceiling for backoff, and long enough for any
            # sensible rate limit.
            retry_after_max=120,
            raise_on_status=False,
        )
        adapter = _UploadAdapter(
            max_retries=retry,
            pool_connections=cls.POOL_SIZE,
            pool_maxsize=cls.POOL_SIZE,
        )
        session = _DefaultSession()
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def close(self) -> None:
        """Closes the session this client built, releasing pooled connections.

        A session passed to the constructor belongs to the caller, who may be
        sharing it with other clients, so it is left open. Closing it is theirs
        to do.
        """
        if self._owns_session:
            self.session.close()

    def __enter__(self: _ClientT) -> _ClientT:
        """Returns the client itself, for use as a context manager."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Calls :meth:`close` on exit, suppressing nothing."""
        self.close()

    def _validate_method(self, method: str) -> str:
        """Normalizes and validates an HTTP method name."""
        normalized_method = method.upper()
        if normalized_method not in self.allowed_methods:
            allowed_methods = ", ".join(sorted(self.allowed_methods))
            raise ValueError(
                f"Unsupported HTTP method. Allowed methods: {allowed_methods}"
            )
        return normalized_method

    def make_request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Send an HTTP request and return its response.

        The session's adapter handles retries with exponential backoff. See the
        class docstring for which failures are retried for each method.

        A `GET` sent while `show_progress` is on streams its body and drains it
        through a progress bar into a buffer, so the response that comes back is
        fully read. A caller who passes `stream=True` opts out of that: the body
        is left unread for them to iterate, and no bar is drawn.

        Args:
            method (str): The HTTP method to use (e.g., 'GET', 'POST').
            url (str): The URL to send the request to.
            **kwargs: Keyword arguments passed to `requests.Session.request`,
                except `timeout`, which is set on the client and raises a
                `TypeError` if passed here.

        Returns:
            requests.Response: The HTTP response object.

        Raises:
            ValueError: If the specified HTTP method is not supported. Nothing
                has been sent.
            HTTPConnectionError: If a connection error occurs after all retries.
            ResponseError: If an HTTP error status code is received after all retries.
            HTTPClientError: If an upload cannot be rewound, if a reply is
                malformed, or for other request-related errors. A `ValueError`
                raised while the request is prepared or sent, such as one from
                your own upload generator, is wrapped too and kept as
                `__cause__`.
        """
        normalized_method = self._validate_method(method)
        verbose = self.verbose
        shown_url = _shown_url(url)

        # Ask for an unread body when we need to feed the progress bar.
        # An explicit stream belongs to the caller once we hand it over.
        buffer_body = should_buffer(normalized_method, self.show_progress, kwargs)
        if buffer_body:
            kwargs["stream"] = True

        if verbose:
            print(
                for_stdout(
                    f"[VERBOSE] Sending {normalized_method} request to {shown_url} "
                    f"with {_redacted(kwargs)}"
                )
            )

        try:
            try:
                response = self.session.request(
                    method=normalized_method, url=url, timeout=self.timeout, **kwargs
                )
            except (requests.exceptions.RequestException, RecursionError):
                # The clauses below handle the first. The second comes from a
                # caller's `json=` argument, nested too deeply to encode.
                raise
            except (
                HTTPError,
                ValueError,
                OverflowError,
                RuntimeError,
                KeyError,
                *_DECODER_ERRORS,
            ) as e:
                # Requests lets these through when urllib3 cannot rewind an upload
                # or when a reply has a malformed Location, Retry-After or redirect
                # body, or a digest challenge with no realm. The server may have
                # acted on the request, so a ValueError here would mislead the
                # caller. Only this call is covered: a print that fails is not a
                # failed request.
                reason = _shown_error(e, url)
                if verbose:
                    print(for_stdout(f"[VERBOSE] RequestException: {reason}"))
                raise HTTPClientError(f"Request failed: {reason}") from e
            try:
                response.raise_for_status()
            except requests.exceptions.HTTPError:
                if buffer_body:
                    release(response)
                raise

            # Until return, even an explicit stream has no caller to close it.
            with close_on_failure(response):
                if verbose:
                    print(
                        f"[VERBOSE] Received response with status {response.status_code} and headers {response.headers}"
                    )

                if buffer_body:
                    buffer_into(
                        response,
                        chunk_size=self.DOWNLOAD_CHUNK_SIZE,
                        min_size=self.MIN_SIZE_FOR_PROGRESS,
                        desc=f"Downloading {shown_url}",
                    )

            return response

        except requests.exceptions.HTTPError as e:
            reason = _shown_error(e, url)
            if verbose:
                with close_on_failure(e.response):
                    print(for_stdout(f"[VERBOSE] HTTPError: {reason}"))
            raise ResponseError(f"HTTP error occurred: {reason}") from e
        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.RetryError,
        ) as e:
            reason = _shown_error(e, url)
            if verbose:
                print(for_stdout(f"[VERBOSE] ConnectionError: {reason}"))
            raise HTTPConnectionError(
                f"Failed to connect to {shown_url}: {reason}"
            ) from e
        except requests.exceptions.RequestException as e:
            reason = _shown_error(e, url)
            if verbose:
                print(for_stdout(f"[VERBOSE] RequestException: {reason}"))
            raise HTTPClientError(f"Request failed: {reason}") from e

    # The verb methods below are `make_request` with the method fixed.
    # They carry no behaviour of their own, so they do not restate its contract:
    # arguments, return value and exceptions are documented once, there and in
    # `docs/reference/python-api.md`, rather than once per verb here.

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        """Sends a GET request. See :meth:`make_request` for the contract."""
        return self.make_request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> requests.Response:
        """Sends a POST request. See :meth:`make_request` for the contract."""
        return self.make_request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> requests.Response:
        """Sends a PUT request. See :meth:`make_request` for the contract."""
        return self.make_request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> requests.Response:
        """Sends a PATCH request. See :meth:`make_request` for the contract."""
        return self.make_request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> requests.Response:
        """Sends a DELETE request. See :meth:`make_request` for the contract."""
        return self.make_request("DELETE", url, **kwargs)

    def head(self, url: str, **kwargs: Any) -> requests.Response:
        """Sends a HEAD request. See :meth:`make_request` for the contract."""
        return self.make_request("HEAD", url, **kwargs)

    def options(self, url: str, **kwargs: Any) -> requests.Response:
        """Sends an OPTIONS request. See :meth:`make_request` for the contract."""
        return self.make_request("OPTIONS", url, **kwargs)
