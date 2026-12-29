"""HTTP request orchestration over validated numeric HTTPS connections.

This is the highest-level private seam: it coordinates already-separated
policy, resolution, numeric connection, TLS, response, redirect, and pooling
operations. It owns request lifecycle state but does not reimplement the
lower-level security decisions.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import time
from dataclasses import dataclass
from typing import Iterable, Mapping
from urllib.parse import urljoin

from .address import validate_address
from .connector import (
    SocketAddressConnector,
    _default_ssl_context,
    _validate_ssl_context,
)
from .errors import (
    CONNECTION_FAILED,
    CONNECTION_TIMEOUT,
    CROSS_ORIGIN_REDIRECT,
    HTTP_IO_FAILED,
    HTTP_PROTOCOL_FAILED,
    HTTP_TIMEOUT,
    REDIRECT_LIMIT_EXCEEDED,
    REDIRECT_LOCATION_INVALID,
    REDIRECT_LOOP,
    RESPONSE_TOO_LARGE,
    TLS_CERTIFICATE_FAILED,
    TLS_FAILED,
    HTTPSTransportError,
    _policy_error,
    _transport_error,
)
from .policy import (
    _absolute_url_for_target,
    _headers_with_host,
    _normalize_allowed_hosts,
    _normalize_body,
    _normalize_redirect_policy,
    _redirect_method_and_body,
    _strip_body_framing_headers,
    _strip_cross_origin_sensitive_headers,
    _validate_headers,
    _validate_max_connection_attempts,
    _validate_max_response_bytes,
    _validate_method,
    _validate_revalidate_dns_on_reuse,
    _validate_target,
    _validate_timeout,
    parse_https_url,
)
from .resolver import DNSAddressResolver, SystemAddressResolver, _resolve_and_validate
from .types import (
    AddressConnector,
    AddressResolver,
    HTTPMethod,
    HTTPSRedirectPolicy,
    HTTPSRequestTarget,
    HTTPSResponse,
    ResolvedAddress,
)

_MAX_IDLE_CONNECTIONS = 8
_IDLE_CONNECTION_TIMEOUT_SECONDS = 30.0
_DEFAULT_TIMEOUT_SECONDS = 10.0
_DEFAULT_MAX_RESPONSE_BYTES = 1024 * 1024
_DEFAULT_MAX_CONNECTION_ATTEMPTS = 4
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


def _response_too_large(max_response_bytes: int) -> HTTPSTransportError:
    """Create the non-retryable response-size transport error."""
    return HTTPSTransportError(RESPONSE_TOO_LARGE, retryable=False, details={"max_response_bytes": max_response_bytes})


def _read_limited_body(response: http.client.HTTPResponse, max_response_bytes: int) -> bytes:
    """Read a response body while enforcing the configured size limit."""
    if response.length is not None and response.length > max_response_bytes:
        raise _response_too_large(max_response_bytes)
    body = response.read(max_response_bytes + 1)
    if len(body) > max_response_bytes:
        raise _response_too_large(max_response_bytes)
    return body


def _origin_for_target(target: HTTPSRequestTarget) -> tuple[str, str, int]:
    """Return the scheme/host/port tuple used to key pooled connections."""
    return (target.scheme, target.hostname, target.port)


def _origin_to_string(origin: tuple[str, str, int]) -> str:
    """Render an origin tuple for safe policy-error details."""
    scheme, hostname, port = origin
    return f"{scheme}://{hostname}:{port}"


def _redirect_key(target: HTTPSRequestTarget) -> tuple[str, str, int, str, str]:
    """Return the normalized identity used for redirect-loop detection."""
    return (target.scheme, target.hostname, target.port, target.path, target.query)


def _redirect_location(headers: tuple[tuple[str, str], ...]) -> str | None:
    """Extract one unambiguous Location header from a response."""
    redirect_locations = [value.strip() for name, value in headers if name.lower() == "location"]
    if not redirect_locations:
        return None

    unique_locations = set(redirect_locations)
    if len(unique_locations) > 1:
        raise HTTPSTransportError(
            REDIRECT_LOCATION_INVALID,
            retryable=False,
            details={"reason": "conflicting_location_headers"},
        )

    location = redirect_locations[0]
    return location if location else None


def _redirect_target(current_target: HTTPSRequestTarget, location: str) -> HTTPSRequestTarget:
    """Resolve and parse a redirect location relative to the current target."""
    return parse_https_url(urljoin(_absolute_url_for_target(current_target), location))


@dataclass(frozen=True, slots=True)
class _PreparedRequest:
    """A fully validated request, ready to be sent over a connected socket."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None
    timeout: float
    max_response_bytes: int


@dataclass(frozen=True, slots=True)
class _RequestOptions:
    """Validated options shared by every request in a redirect chain."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None
    timeout: float
    max_response_bytes: int
    follow_redirects: bool
    max_redirects: int
    allow_cross_origin_redirects: bool


@dataclass(frozen=True, slots=True)
class _RedirectRequest:
    """Validated request state for the next redirect hop."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None


@dataclass(slots=True)
class _RedirectState:
    """Mutable redirect-loop state for request execution."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None
    redirects_followed: int = 0


@dataclass(slots=True)
class _PooledConnection:
    """An idle HTTP connection bound to one validated endpoint and origin."""

    origin: tuple[str, str, int]
    address: ResolvedAddress
    connection: http.client.HTTPConnection
    last_used: float


class _ConnectionPool:
    """Manage idle HTTP connections without owning request policy."""

    def __init__(self) -> None:
        """Create an empty pool of idle connections."""
        self._idle_connections: dict[tuple[str, str, int], list[_PooledConnection]] = {}

    def acquire(
        self,
        target: HTTPSRequestTarget,
        addresses: tuple[ResolvedAddress, ...] | None,
        timeout: float,
    ) -> _PooledConnection | None:
        """Acquire a reusable connection matching the target and addresses."""
        self._expire_idle_connections()
        origin = _origin_for_target(target)
        pooled_connections = self._idle_connections.get(origin)
        if not pooled_connections:
            return None

        validated_addresses = set(addresses) if addresses is not None else None
        while pooled_connections:
            pooled_connection = pooled_connections.pop()
            if pooled_connection.connection.sock is None or (
                validated_addresses is not None and pooled_connection.address not in validated_addresses
            ):
                pooled_connection.connection.close()
                continue
            pooled_connection.last_used = time.monotonic()
            pooled_connection.connection.timeout = timeout
            if isinstance(pooled_connection.connection.sock, socket.socket):
                pooled_connection.connection.sock.settimeout(timeout)
            if not pooled_connections:
                self._idle_connections.pop(origin, None)
            return pooled_connection

        self._idle_connections.pop(origin, None)
        return None

    def release(self, pooled_connection: _PooledConnection) -> None:
        """Return a reusable connection to the bounded idle pool."""
        if pooled_connection.connection.sock is None:
            pooled_connection.connection.close()
            return

        pooled_connection.last_used = time.monotonic()
        self._idle_connections.setdefault(pooled_connection.origin, []).append(pooled_connection)
        self._evict_excess_connections()

    def close(self) -> None:
        """Close and remove every idle connection in the pool."""
        idle_connections = tuple(connection for connections in self._idle_connections.values() for connection in connections)
        self._idle_connections.clear()
        for pooled_connection in idle_connections:
            pooled_connection.connection.close()

    def _expire_idle_connections(self) -> None:
        """Discard idle or already-closed connections past their expiry."""
        cutoff = time.monotonic() - _IDLE_CONNECTION_TIMEOUT_SECONDS
        for origin, pooled_connections in tuple(self._idle_connections.items()):
            retained_connections: list[_PooledConnection] = []
            for pooled_connection in pooled_connections:
                if pooled_connection.last_used <= cutoff or pooled_connection.connection.sock is None:
                    pooled_connection.connection.close()
                else:
                    retained_connections.append(pooled_connection)
            if retained_connections:
                self._idle_connections[origin] = retained_connections
            else:
                self._idle_connections.pop(origin, None)

    def _evict_excess_connections(self) -> None:
        """Evict the oldest idle connections above the global pool limit."""
        idle_connections = [connection for connections in self._idle_connections.values() for connection in connections]
        excess_count = len(idle_connections) - _MAX_IDLE_CONNECTIONS
        if excess_count <= 0:
            return

        for pooled_connection in sorted(idle_connections, key=lambda connection: connection.last_used)[:excess_count]:
            connections = self._idle_connections[pooled_connection.origin]
            connections.remove(pooled_connection)
            if not connections:
                self._idle_connections.pop(pooled_connection.origin)
            pooled_connection.connection.close()


class SafeHTTPSClient:
    """Send policy-enforced HTTPS requests to caller-controlled targets.

    This client is the primary SSRF-protection boundary for complete HTTPS
    exchanges. It preserves the address decisions made during validation
    instead of passing the original hostname to another client for a second
    DNS lookup.

    The client parses and validates each target, resolves hostnames before a
    new connection, validates every resolver answer, connects directly to a
    validated numeric address, and verifies TLS against the logical
    hostname. It owns a bounded idle keep-alive pool and can optionally
    revalidate DNS before reusing a pooled connection.

    Use this class for complete HTTPS exchanges. Use :func:`parse_https_url`,
    :func:`validate`, or :func:`validate_target` when a caller needs a
    validation result without making a request.

    Args:
        resolver: Optional :class:`AddressResolver` implementation. If omitted,
            :class:`DNSAddressResolver` is used.
        connector: Optional :class:`AddressConnector` implementation. If
            omitted, :class:`SocketAddressConnector` is used.
        ssl_context: Optional verified TLS context. Supplied contexts must
            require certificate verification, hostname checking, and TLS 1.2
            or newer.
        revalidate_dns_on_reuse: Resolve and validate the current answers
            before reusing an idle connection when ``True``. The default
            reuses a still-live pooled connection without another lookup.
        max_connection_attempts: Maximum number of validated addresses tried
            for one new connection, defaulting to ``4``.
        allowed_hosts: Optional exact allowlist of normalized hostnames or IP
            literals applied to the initial target and every redirect target.

    Raises:
        HTTPSPolicyError: If client configuration or the TLS context is
            invalid.
    """

    def __init__(
        self,
        resolver: AddressResolver | None = None,
        connector: AddressConnector | None = None,
        ssl_context: ssl.SSLContext | None = None,
        *,
        revalidate_dns_on_reuse: bool = False,
        max_connection_attempts: int = _DEFAULT_MAX_CONNECTION_ATTEMPTS,
        allowed_hosts: Iterable[str] | None = None,
    ) -> None:
        _validate_revalidate_dns_on_reuse(revalidate_dns_on_reuse)
        _validate_max_connection_attempts(max_connection_attempts)
        self.resolver = resolver if resolver is not None else DNSAddressResolver()
        self.connector = connector if connector is not None else SocketAddressConnector()
        self.ssl_context = _default_ssl_context() if ssl_context is None else ssl_context
        self.revalidate_dns_on_reuse = revalidate_dns_on_reuse
        self.max_connection_attempts = max_connection_attempts
        self.allowed_hosts = _normalize_allowed_hosts(allowed_hosts)
        _validate_ssl_context(self.ssl_context)
        self._connection_pool = _ConnectionPool()

    def request(
        self,
        method: HTTPMethod | str,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send one validated HTTPS request and fully read its response.

        This request path protects against DNS-rebinding SSRF by validating
        every resolver answer and connecting to a validated numeric address.
        TLS still verifies the original logical hostname, preserving SNI and
        certificate validation.

        A string target is parsed with :func:`parse_https_url`; an existing
        :class:`HTTPSRequestTarget` is revalidated before network access.
        Headers, method, body, timeout, response size, and redirect options
        are validated before opening a socket. Redirects are disabled unless
        ``redirect_policy.follow_redirects`` is true.

        Args:
            method: An :class:`HTTPMethod` value or a valid HTTP method token.
            target: An absolute HTTPS URL or a pre-parsed request target.
            headers: Optional ASCII request headers. Header names are unique
                case-insensitively and ``Host`` is managed by the client.
            body: Optional UTF-8 string or bytes-like request body.
            timeout: Positive socket and HTTP timeout in seconds.
            max_response_bytes: Positive response-body size limit. The body is
                read at most one byte beyond this limit to detect overflow.
            redirect_policy: Optional redirect configuration. Redirects remain
                disabled when omitted.

        Returns:
            An :class:`HTTPSResponse` containing the status, headers, and
            fully read bounded body.

        Raises:
            HTTPSPolicyError: If request arguments, the target, or redirect
                policy violates the HTTPS policy.
            HTTPSTransportError: If DNS, connection, TLS, HTTP, redirect, or
                response-body processing fails.
        """
        options = self._prepare_request(
            method,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )
        return self._request_with_redirects(options)

    def get(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send a GET request with the shared client policy.

        Args:
            target: An HTTPS URL or :class:`HTTPSRequestTarget`.
            headers: Optional validated request headers.
            timeout: Positive socket and HTTP timeout in seconds.
            max_response_bytes: Positive response-body size limit.
            redirect_policy: Optional redirect configuration.
        """
        return self.request(
            HTTPMethod.GET,
            target,
            headers=headers,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def post(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send a POST request with an optional body.

        Args:
            target: An HTTPS URL or :class:`HTTPSRequestTarget`.
            headers: Optional validated request headers.
            body: Optional UTF-8 string or bytes-like request body.
            timeout: Positive socket and HTTP timeout in seconds.
            max_response_bytes: Positive response-body size limit.
            redirect_policy: Optional redirect configuration.
        """
        return self.request(
            HTTPMethod.POST,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def put(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send a PUT request with an optional body.

        Arguments have the same meaning as :meth:`post`.
        """
        return self.request(
            HTTPMethod.PUT,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def patch(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send a PATCH request with an optional body.

        Arguments have the same meaning as :meth:`post`.
        """
        return self.request(
            HTTPMethod.PATCH,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def delete(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send a DELETE request with an optional body.

        Arguments have the same meaning as :meth:`post`.
        """
        return self.request(
            HTTPMethod.DELETE,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def head(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send a HEAD request without a request body.

        Args:
            target: An HTTPS URL or :class:`HTTPSRequestTarget`.
            headers: Optional validated request headers.
            timeout: Positive socket and HTTP timeout in seconds.
            max_response_bytes: Positive response-body size limit.
            redirect_policy: Optional redirect configuration.
        """
        return self.request(
            HTTPMethod.HEAD,
            target,
            headers=headers,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def options(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send an OPTIONS request.

        Arguments have the same meaning as :meth:`get`.
        """
        return self.request(
            HTTPMethod.OPTIONS,
            target,
            headers=headers,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def _prepare_request(
        self,
        method: HTTPMethod | str,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None,
        body: bytes | bytearray | memoryview | str | None,
        timeout: float,
        max_response_bytes: int,
        redirect_policy: HTTPSRedirectPolicy | None,
    ) -> _RequestOptions:
        normalized_method = _validate_method(method)
        _validate_timeout(timeout)
        _validate_max_response_bytes(max_response_bytes)
        (
            normalized_follow_redirects,
            normalized_max_redirects,
            normalized_allow_cross_origin_redirects,
        ) = _normalize_redirect_policy(redirect_policy)

        normalized_target = _validate_target(
            parse_https_url(target) if isinstance(target, str) else target,
            self.allowed_hosts,
        )
        return _RequestOptions(
            method=normalized_method,
            target=normalized_target,
            headers=_validate_headers(headers),
            body=_normalize_body(body),
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            follow_redirects=normalized_follow_redirects,
            max_redirects=normalized_max_redirects,
            allow_cross_origin_redirects=normalized_allow_cross_origin_redirects,
        )

    def _request_with_redirects(self, options: _RequestOptions) -> HTTPSResponse:
        state = _RedirectState(
            method=options.method,
            target=options.target,
            headers=options.headers,
            body=options.body,
        )
        visited_redirects = {_redirect_key(state.target)}

        while True:
            prepared = _PreparedRequest(
                method=state.method,
                target=state.target,
                headers=_headers_with_host(state.headers, state.target.host_header),
                body=state.body,
                timeout=options.timeout,
                max_response_bytes=options.max_response_bytes,
            )
            response = self._request_once(prepared)
            if not options.follow_redirects or response.status_code not in _REDIRECT_STATUS_CODES:
                return response

            redirect_request = self._prepare_redirect_request(
                current_method=state.method,
                current_target=state.target,
                current_headers=state.headers,
                current_body=state.body,
                response=response,
                redirects_followed=state.redirects_followed,
                max_redirects=options.max_redirects,
                visited_redirects=visited_redirects,
                allow_cross_origin_redirects=options.allow_cross_origin_redirects,
            )
            if redirect_request is None:
                return response

            state.method = redirect_request.method
            state.target = redirect_request.target
            state.headers = redirect_request.headers
            state.body = redirect_request.body
            state.redirects_followed += 1

    def _prepare_redirect_request(
        self,
        *,
        current_method: str,
        current_target: HTTPSRequestTarget,
        current_headers: Mapping[str, str],
        current_body: bytes | None,
        response: HTTPSResponse,
        redirects_followed: int,
        max_redirects: int,
        visited_redirects: set[tuple[str, str, int, str, str]],
        allow_cross_origin_redirects: bool,
    ) -> _RedirectRequest | None:
        location = _redirect_location(response.headers)
        if location is None:
            return None

        if redirects_followed >= max_redirects:
            raise HTTPSTransportError(
                REDIRECT_LIMIT_EXCEEDED,
                retryable=False,
                details={"max_redirects": max_redirects},
            )

        next_target = _validate_target(_redirect_target(current_target, location), self.allowed_hosts)
        next_headers = current_headers
        current_origin = _origin_for_target(current_target)
        next_origin = _origin_for_target(next_target)
        if current_origin != next_origin:
            if not allow_cross_origin_redirects:
                raise _policy_error(
                    CROSS_ORIGIN_REDIRECT,
                    source_origin=_origin_to_string(current_origin),
                    redirect_origin=_origin_to_string(next_origin),
                )
            next_headers = _strip_cross_origin_sensitive_headers(next_headers)

        next_redirect_key = _redirect_key(next_target)
        if next_redirect_key in visited_redirects:
            raise HTTPSTransportError(
                REDIRECT_LOOP,
                retryable=False,
                details={"reason": "redirect_target_revisited"},
            )
        visited_redirects.add(next_redirect_key)

        next_method, next_body = _redirect_method_and_body(response.status_code, current_method, current_body)
        if current_body is not None and next_body is None:
            next_headers = _strip_body_framing_headers(next_headers)
        return _RedirectRequest(next_method, next_target, next_headers, next_body)

    def close(self) -> None:
        """Close all idle connections owned by this client.

        Active requests are not interrupted. Call this method when the client
        is no longer needed, or use the client as a context manager.
        """

        self._connection_pool.close()

    def __enter__(self) -> SafeHTTPSClient:
        return self

    def __exit__(self, _exc_type: object, _exc_value: object, _traceback: object) -> None:
        self.close()

    def _request_once(self, request: _PreparedRequest) -> HTTPSResponse:
        addresses: tuple[ResolvedAddress, ...] | None = None
        if self.revalidate_dns_on_reuse:
            addresses = self._resolve(request.target)
        pooled_connection = self._connection_pool.acquire(request.target, addresses, request.timeout)
        if pooled_connection is None:
            if addresses is None:
                addresses = self._resolve(request.target)
            pooled_connection = self._open_connection(request.target, addresses, request.timeout)
        return self._request_over_connection(pooled_connection, request)

    def _open_connection(
        self,
        target: HTTPSRequestTarget,
        addresses: Iterable[ResolvedAddress],
        timeout: float,
    ) -> _PooledConnection:
        address, raw_socket = self._connect(addresses, timeout)
        tls_socket = self._wrap_tls(raw_socket, target.hostname)
        connection = http.client.HTTPConnection(target.hostname, target.port, timeout=timeout)
        connection.sock = tls_socket
        return _PooledConnection(
            origin=_origin_for_target(target),
            address=address,
            connection=connection,
            last_used=time.monotonic(),
        )

    def _connect(self, addresses: Iterable[ResolvedAddress], timeout: float) -> tuple[ResolvedAddress, socket.socket]:
        last_connection_error: HTTPSTransportError | None = None
        attempted_addresses = tuple(addresses)[: self.max_connection_attempts]
        for address in attempted_addresses:
            try:
                return address, self.connector.connect(address, timeout)
            except HTTPSTransportError as error:
                if error.code not in {CONNECTION_FAILED, CONNECTION_TIMEOUT}:
                    raise
                last_connection_error = error
            except OSError as error:
                code = CONNECTION_TIMEOUT if isinstance(error, (socket.timeout, TimeoutError)) else CONNECTION_FAILED
                last_connection_error = _transport_error(code, error)

        if last_connection_error is not None:
            raise last_connection_error
        raise HTTPSTransportError(CONNECTION_FAILED)

    def _resolve(self, target: HTTPSRequestTarget) -> tuple[ResolvedAddress, ...]:
        if target.ip_address is not None:
            return (validate_address(ResolvedAddress.from_ip(target.ip_address, target.port)),)
        return _resolve_and_validate(self.resolver, target.hostname, target.port)

    def _wrap_tls(self, raw_socket: socket.socket, hostname: str) -> ssl.SSLSocket:
        try:
            return self.ssl_context.wrap_socket(raw_socket, server_hostname=hostname)
        except ssl.CertificateError as error:
            raw_socket.close()
            raise _transport_error(TLS_CERTIFICATE_FAILED, error, retryable=False) from None
        except OSError as error:
            raw_socket.close()
            raise _transport_error(TLS_FAILED, error) from None

    def _request_over_connection(self, pooled_connection: _PooledConnection, request: _PreparedRequest) -> HTTPSResponse:
        target = request.target
        connection = pooled_connection.connection
        reusable = False
        try:
            connection.request(
                request.method,
                target.request_target,
                body=request.body,
                headers=dict(request.headers),
                encode_chunked=False,
            )
            response = connection.getresponse()
            response_body = _read_limited_body(response, request.max_response_bytes)
            response_headers: tuple[tuple[str, str], ...] = tuple((name, value) for name, value in response.getheaders())
            reusable = not getattr(response, "will_close", True) and connection.sock is not None
            return HTTPSResponse(response.status, response.reason, response_headers, response_body)
        except (socket.timeout, TimeoutError) as error:
            raise _transport_error(HTTP_TIMEOUT, error) from None
        except http.client.HTTPException as error:
            raise _transport_error(HTTP_PROTOCOL_FAILED, error) from None
        except OSError as error:
            raise _transport_error(HTTP_IO_FAILED, error) from None
        finally:
            if reusable:
                self._connection_pool.release(pooled_connection)
            else:
                connection.close()


__all__ = [
    "AddressConnector",
    "AddressResolver",
    "DNSAddressResolver",
    "HTTPSRedirectPolicy",
    "HTTPSRequestTarget",
    "HTTPSResponse",
    "HTTPMethod",
    "SafeHTTPSClient",
    "SocketAddressConnector",
    "SystemAddressResolver",
    "ResolvedAddress",
    "_ConnectionPool",
    "_PooledConnection",
    "_IDLE_CONNECTION_TIMEOUT_SECONDS",
    "_MAX_IDLE_CONNECTIONS",
]
