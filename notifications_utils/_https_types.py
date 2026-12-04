"""Shared value objects and interfaces for safe HTTPS requests.

The types in this module are the narrow contracts between policy, resolution,
connection, and HTTP orchestration. They carry decisions across those seams
without making the lower-level layers depend on the client implementation.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Protocol, TypeAlias

from ._https_errors import INVALID_PORT, INVALID_RESOLVED_ADDRESS, HTTPSPolicyError

IPAddress: TypeAlias = ipaddress.IPv4Address | ipaddress.IPv6Address
SocketAddress: TypeAlias = tuple[str, int] | tuple[str, int, int, int]
_DEFAULT_HTTPS_PORT = 443
_MIN_PORT = 1
_MAX_PORT = 65535


def _is_valid_port(port: object) -> bool:
    """Return whether a value is a valid non-boolean TCP port."""
    return isinstance(port, int) and not isinstance(port, bool) and _MIN_PORT <= port <= _MAX_PORT


@dataclass(frozen=True, slots=True)
class ResolvedAddress:
    """A validated candidate numeric endpoint returned by an address resolver.

    Instances retain the socket family, parsed IP address, destination port,
    and IPv6 scope identifier needed to connect without resolving a hostname
    again. Construct one with :meth:`from_ip`; use :attr:`sockaddr` when
    passing it to a socket. Address safety is checked separately by
    :func:`validate_address` and :func:`validate_resolved_addresses`.

    Attributes:
        family: ``socket.AF_INET`` or ``socket.AF_INET6``.
        address: The parsed IPv4 or IPv6 address.
        port: The destination port, from 1 through 65535.
        scope_id: The IPv6 scope identifier retained for socket compatibility.
            Non-zero values are rejected by address policy.
    """

    family: int
    address: IPAddress
    port: int
    scope_id: int = 0

    @classmethod
    def from_ip(
        cls,
        address: str | IPAddress,
        port: int = _DEFAULT_HTTPS_PORT,
        scope_id: int = 0,
    ) -> ResolvedAddress:
        """Create a resolved address from an IPv4 or IPv6 address.

        ``address`` may be an :mod:`ipaddress` object or its textual form.
        The port must be in the range 1 through 65535. IPv6 scope identifiers
        are not accepted in textual addresses; ``scope_id`` is retained only
        for socket-address compatibility and is rejected by address policy
        validation when non-zero.

        Raises:
            HTTPSPolicyError: If the address or port is malformed.
        """
        if isinstance(address, str) and "%" in address:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)
        try:
            parsed_address = (
                address if isinstance(address, (ipaddress.IPv4Address, ipaddress.IPv6Address)) else ipaddress.ip_address(address)
            )
        except ValueError:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS) from None
        if isinstance(parsed_address, ipaddress.IPv6Address) and parsed_address.scope_id:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)

        if not _is_valid_port(port):
            raise HTTPSPolicyError(INVALID_PORT)
        if not isinstance(scope_id, int) or isinstance(scope_id, bool) or scope_id < 0:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)

        family = socket.AF_INET6 if isinstance(parsed_address, ipaddress.IPv6Address) else socket.AF_INET
        return cls(family=family, address=parsed_address, port=port, scope_id=scope_id)

    @property
    def sockaddr(self) -> SocketAddress:
        """Return the family-specific tuple expected by ``socket.connect``.

        Raises:
            HTTPSPolicyError: If the stored port or address family is invalid.
        """
        if not _is_valid_port(self.port):
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)
        if self.family == socket.AF_INET:
            return (str(self.address), self.port)
        if self.family == socket.AF_INET6:
            return (str(self.address).split("%", 1)[0], self.port, 0, self.scope_id)
        raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)


@dataclass(frozen=True, slots=True)
class HTTPSRequestTarget:
    """A normalized, policy-checked HTTPS request target.

    This object carries the logical origin and request path used by the
    transport. It is intentionally separate from a raw URL so callers can
    validate it once and pass the normalized representation through DNS,
    connection, TLS, and HTTP layers.

    Attributes:
        hostname: Lowercase ASCII hostname or the textual IP literal.
        port: Destination port.
        path: Absolute request path, defaulting to ``"/"``.
        query: Query string without the leading ``"?"``.
        explicit_port: Whether the URL explicitly supplied the port.
        ip_address: Parsed address for an IP-literal target, otherwise
            ``None``.
    """

    hostname: str
    port: int
    path: str
    query: str
    explicit_port: bool = False
    ip_address: IPAddress | None = None

    @property
    def scheme(self) -> str:
        """Return the fixed HTTPS scheme."""
        return "https"

    @property
    def is_ip_literal(self) -> bool:
        """Whether this target bypasses hostname resolution."""
        return self.ip_address is not None

    @property
    def request_target(self) -> str:
        """Return the path and query suitable for an HTTP request line."""
        return self.path + (f"?{self.query}" if self.query else "")

    @property
    def host_header(self) -> str:
        """Return the host header reconstructed from the validated origin."""
        host = f"[{self.hostname}]" if isinstance(self.ip_address, ipaddress.IPv6Address) else self.hostname
        return f"{host}:{self.port}" if self.explicit_port else host


class HTTPMethod(str, Enum):
    """HTTP method tokens accepted by :class:`SafeHTTPSClient`.

    The enum is optional; request methods may also be supplied as uppercase or
    lowercase strings containing a valid HTTP token. The enum values are
    ``CONNECT``, ``DELETE``, ``GET``, ``HEAD``, ``OPTIONS``, ``PATCH``,
    ``POST``, ``PUT``, and ``TRACE``.
    """

    CONNECT = "CONNECT"
    DELETE = "DELETE"
    GET = "GET"
    HEAD = "HEAD"
    OPTIONS = "OPTIONS"
    PATCH = "PATCH"
    POST = "POST"
    PUT = "PUT"
    TRACE = "TRACE"


@dataclass(frozen=True, slots=True)
class HTTPSRedirectPolicy:
    """Configure redirect handling for :class:`SafeHTTPSClient`.

    Redirects are disabled by default. When enabled, only the supported 3xx
    status codes are followed, and every hop repeats URL, host, DNS, address,
    TLS, and connection policy checks.

    Attributes:
        follow_redirects: Whether supported redirects should be followed.
        max_redirects: Maximum number of redirect hops. The value must be
            non-negative.
        allow_cross_origin_redirects: Whether redirects changing scheme,
            hostname, or port are allowed. Sensitive headers are stripped
            before an allowed cross-origin hop.
    """

    follow_redirects: bool = False
    max_redirects: int = 5
    allow_cross_origin_redirects: bool = False


class AddressResolver(Protocol):
    """Interface for resolving a hostname before a numeric connection.

    Implementations must return every resolver answer as a
    :class:`ResolvedAddress`. The client validates the complete returned set
    before selecting an address, so an injected resolver does not bypass
    address policy.
    """

    def resolve(self, hostname: str, port: int) -> Iterable[ResolvedAddress]:
        """Resolve ``hostname`` and ``port`` into numeric candidates."""
        ...


class AddressConnector(Protocol):
    """Interface for opening a socket to a validated numeric address.

    Implementations must connect to the supplied address directly rather than
    resolving a hostname. The client supplies a timeout per connection attempt
    and performs TLS and HTTP setup after this method returns.
    """

    def connect(self, address: ResolvedAddress, timeout: float) -> socket.socket:
        """Open and return a socket connected to ``address``."""
        ...


@dataclass(frozen=True, slots=True)
class HTTPSResponse:
    """A fully read, size-bounded HTTPS response.

    Attributes:
        status_code: Numeric HTTP response status.
        reason: HTTP reason phrase.
        headers: Response headers in their received order.
        body: Fully read response body, never larger than the configured
            response limit.
    """

    status_code: int
    reason: str
    headers: tuple[tuple[str, str], ...]
    body: bytes

    @property
    def status(self) -> int:
        """Return ``status_code`` as a compatibility alias."""
        return self.status_code
